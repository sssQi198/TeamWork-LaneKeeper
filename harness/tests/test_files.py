"""Group files: upload, extraction, download, delete, and assistant reads."""

import re
import zipfile
from io import BytesIO
from urllib.parse import unquote

from fastapi.testclient import TestClient
from tests.conftest import ADMIN_PASSWORD, assert_error, bearer
from tests.scripted_model import ScriptedModel, Step
from tests.test_assistant import _serve
from tests.test_messages import _group, _register, _staff
from tests.test_realtime import _ready

from harness.app import create_app
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.files.content import DOCX_MIME, PDF_MIME
from harness.files.names import attachment_filename
from harness.files.status import NO_TEXT_TOOL_MESSAGE
from harness.services.accounts import create_user
from harness.services.files import read_excerpt

_STORED_NAME = re.compile(r"^[0-9a-f]{32}\.(?:pdf|docx|md|markdown|txt)$")
_FILE_KEYS = {
    "id",
    "original_name",
    "size",
    "mime",
    "uploader_id",
    "text_status",
    "text_chars",
    "created_at",
}


def test_accepted_files_are_stored_extracted_and_announced(client, app, admin) -> None:
    group = _group(client, admin, "甲组")
    other = _group(client, admin, "乙组")
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    carol = _register(client, group["invite_code"], "carol", "卡萝")
    outsider = _register(client, other["invite_code"], "outsider", "外人")
    gid = group["id"]
    samples = (
        ("说明.pdf", pdf_bytes("HarnessPdfText"), "text/html", PDF_MIME, "HarnessPdfText"),
        (
            "说明.docx",
            docx_bytes("项目说明Word"),
            "application/octet-stream",
            DOCX_MIME,
            "项目说明Word",
        ),
        (
            "说明.md",
            "项目说明Markdown\n".encode(),
            "text/plain",
            "text/markdown",
            "项目说明Markdown",
        ),
        ("说明.txt", "项目说明纯文本".encode(), "application/pdf", "text/plain", "项目说明纯文本"),
    )
    with (
        client.websocket_connect(f"/ws/groups/{gid}") as alice_ws,
        client.websocket_connect(f"/ws/groups/{other['id']}") as outsider_ws,
    ):
        _ready(alice_ws, alice["token"])
        _ready(outsider_ws, outsider["token"])
        uploaded = []
        for filename, payload, content_type, _mime, _phrase in samples:
            response = _upload(client, alice["token"], gid, filename, payload, content_type)
            assert response.status_code == 201, response.text
            body = response.json()
            assert set(body) == _FILE_KEYS
            uploaded.append(body)
            events = [alice_ws.receive_json() for _ in range(2)]
            assert [event["type"] for event in events] == ["message.created", "file.uploaded"]
            assert events[1]["data"] == body
            notice = events[0]["data"]
            assert notice["sender"] == {"kind": "system", "user_id": None, "display_name": "系统"}
            assert notice["mention_assistant"] is False
            assert notice["content"] == f"爱丽丝 上传了文件「{filename}」"
            outsider_ws.send_json({"type": "ping"})
            assert outsider_ws.receive_json() == {"type": "pong"}

    listed = client.get(f"/api/groups/{gid}/files", headers=bearer(alice["token"]))
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"files": uploaded}
    carol_list = client.get(f"/api/groups/{gid}/files", headers=bearer(carol["token"]))
    assert carol_list.json() == {"files": uploaded}
    files_dir = app.state.settings.data_dir / "groups" / gid / "files"
    stored = [
        path.name
        for path in files_dir.iterdir()
        if path.is_file() and not path.name.startswith(".")
    ]
    assert len(stored) == 4
    assert all(_STORED_NAME.fullmatch(name) for name in stored)
    raw_list = listed.text
    for name in stored:
        assert name not in raw_list
    assert "stored_name" not in raw_list
    assert str(files_dir) not in raw_list

    paired = zip(uploaded, samples, strict=True)
    for body, (filename, payload, _content_type, mime, phrase) in paired:
        assert body["original_name"] == filename
        assert body["size"] == len(payload)
        assert body["mime"] == mime
        assert body["uploader_id"] == alice["user"]["id"]
        assert body["text_status"] == "ok"
        assert body["created_at"] == "2026-01-01T00:00:00Z"
        extracted = _extracted(app, gid, body["id"])
        assert extracted is not None
        assert phrase in extracted
        assert body["text_chars"] == len(extracted)
        downloaded = client.get(
            f"/api/groups/{gid}/files/{body['id']}",
            headers=bearer(carol["token"]),
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == payload
        assert downloaded.headers["x-content-type-options"] == "nosniff"
        disposition = downloaded.headers["content-disposition"]
        assert disposition.lower().startswith("attachment")
        assert "\r" not in disposition and "\n" not in disposition
        assert filename in unquote(disposition)
        assert all(name not in disposition for name in stored)
        assert downloaded.headers["content-type"].split(";")[0] == mime

    messages = client.get(f"/api/groups/{gid}/messages", headers=bearer(alice["token"]))
    assert [item["content"] for item in messages.json()["messages"]] == [
        f"爱丽丝 上传了文件「{filename}」" for filename, *_rest in samples
    ]
    assert all(item["mention_assistant"] is False for item in messages.json()["messages"])


def test_rejects_forged_extension_and_path_escape(client, app, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    gid = group["id"]
    data_dir = app.state.settings.data_dir
    before = _files_under(data_dir)
    pdf = pdf_bytes("RealPdf")
    word = docx_bytes("RealWord")
    rejected = (
        (b"hello plain", "note.pdf", "file_type_mismatch"),
        (pdf, "note.txt", "file_type_mismatch"),
        (pdf, "note.docx", "file_type_mismatch"),
        (word, "note.pdf", "file_type_mismatch"),
        (b"not really markdown \xff", "note.md", "file_type_mismatch"),
        (_zip_without_document(), "note.docx", "file_type_mismatch"),
        (b"hello", "note.exe", "unsupported_file_type"),
        (b"hello", "note", "unsupported_file_type"),
        (b"hello", "../outside.txt", "invalid_filename"),
        (b"hello", "..\\outside.txt", "invalid_filename"),
        (b"hello", "/tmp/outside.txt", "invalid_filename"),
        (b"hello", "nested/outside.txt", "invalid_filename"),
        (b"hello", "notes\u202e.txt", "invalid_filename"),
    )
    for payload, filename, code in rejected:
        response = _upload(client, alice["token"], gid, filename, payload)
        assert_error(response, 422, code)
    assert _files_under(data_dir) == before
    assert not any(path.name == "outside.txt" for path in data_dir.rglob("*"))
    listed = client.get(f"/api/groups/{gid}/files", headers=bearer(alice["token"]))
    assert listed.json() == {"files": []}


def test_oversize_file_is_rejected(tmp_path, clock) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        file_max_bytes=32,
        _env_file=None,
    )
    app = create_app(settings, clock=clock.now, scheduler_autostart=False)
    with TestClient(app) as client:
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        rejected = _upload(client, alice["token"], gid, "big.txt", b"a" * 33)
        assert_error(rejected, 422, "file_too_large")
        assert "32" in rejected.json()["error"]["message"]
        accepted = _upload(client, alice["token"], gid, "fit.txt", b"a" * 32)
        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["size"] == 32
        assert accepted.json()["text_status"] == "ok"
        assert accepted.json()["text_chars"] == 32
        files_dir = settings.data_dir / "groups" / gid / "files"
        sizes = [
            path.stat().st_size
            for path in files_dir.iterdir()
            if path.is_file() and not path.name.startswith(".")
        ]
        assert sizes == [32]


def test_extracted_text_is_capped(tmp_path, clock) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        file_text_max_chars=5,
        _env_file=None,
    )
    app = create_app(settings, clock=clock.now, scheduler_autostart=False)
    with TestClient(app) as client:
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        response = _upload(client, alice["token"], gid, "long.txt", b"abcdefghij")
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["text_status"] == "truncated"
        assert body["text_chars"] == 5
        assert _extracted(app, gid, body["id"]) == "abcde"
        common = open_common(settings.data_dir)
        try:
            group_db = open_group_db(settings.data_dir, common, gid)
            try:
                excerpt = read_excerpt(group_db, file_id=body["id"], offset=0, limit=20)
            finally:
                group_db.close()
        finally:
            common.close()
        assert excerpt["ok"] is True
        assert excerpt["text"] == "abcde"
        assert "只保存了开头部分" in excerpt["message"]


def test_staff_and_other_students_cannot_read_or_download(client, admin) -> None:
    group = _group(client, admin, "甲组")
    other = _group(client, admin, "乙组")
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    bob = _register(client, other["invite_code"], "bob", "鲍勃")
    teacher = _staff(client, admin, "teacher1", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    uploaded = _upload(client, alice["token"], group["id"], "notes.txt", b"group-a-only")
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()["id"]
    list_url = f"/api/groups/{group['id']}/files"
    file_url = f"{list_url}/{file_id}"
    assert_error(client.get(list_url), 401, "unauthorized")
    assert_error(client.get(file_url), 401, "unauthorized")
    for token in (teacher["token"], ta["token"], admin["token"], bob["token"]):
        assert_error(client.get(list_url, headers=bearer(token)), 403, "forbidden")
        download = client.get(file_url, headers=bearer(token))
        assert_error(download, 403, "forbidden")
        assert download.content != b"group-a-only"
        assert_error(
            client.delete(file_url, headers=bearer(token)),
            403,
            "forbidden",
        )
        forged = _upload(client, token, group["id"], "sneak.txt", b"nope")
        assert_error(forged, 403, "forbidden")
    still = client.get(list_url, headers=bearer(alice["token"]))
    assert [item["id"] for item in still.json()["files"]] == [file_id]
    own = client.get(file_url, headers=bearer(alice["token"]))
    assert own.content == b"group-a-only"
    assert_error(
        client.get(f"{list_url}/99", headers=bearer(alice["token"])),
        404,
        "not_found",
    )


def test_download_name_drops_path_and_controls(client, app, admin) -> None:
    assert attachment_filename("../../说明.txt\r\nX-Evil: 1") == "说明.txtX-Evil: 1"
    assert attachment_filename("..\\..\\说明.txt") == "说明.txt"
    assert attachment_filename("\r\n/../") == "download"
    assert "\n" not in attachment_filename("a\nb.txt")
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    gid = group["id"]
    uploaded = _upload(client, alice["token"], gid, "notes.txt", b"plain")
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()["id"]
    common = open_common(app.state.settings.data_dir)
    try:
        group_db = open_group_db(app.state.settings.data_dir, common, gid)
        try:
            group_db.execute(
                "UPDATE files SET original_name = ? WHERE id = ?",
                ("../../说明.txt\r\nX-Evil: 1", file_id),
            )
        finally:
            group_db.close()
    finally:
        common.close()
    downloaded = client.get(
        f"/api/groups/{gid}/files/{file_id}",
        headers=bearer(alice["token"]),
    )
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == b"plain"
    disposition = downloaded.headers["content-disposition"]
    assert disposition.lower().startswith("attachment")
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    assert "\r" not in disposition and "\n" not in disposition
    shown = unquote(disposition)
    assert "../" not in shown
    assert "\\" not in shown
    assert "说明.txt" in shown


def test_scanned_pdf_is_unreadable_and_the_tool_says_so(tmp_path) -> None:
    model = ScriptedModel(
        [
            Step(tool_name="read_file", arguments={"file_id": 1}),
            Step(text="这份扫描版读不了"),
        ]
    )
    with _serve(tmp_path, model) as (client, app, _settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        uploaded = _upload(client, alice["token"], gid, "scan.pdf", pdf_bytes(None))
        assert uploaded.status_code == 201, uploaded.text
        body = uploaded.json()
        assert body["text_status"] == "no_text"
        assert body["text_chars"] == 0
        assert _extracted(app, gid, body["id"]) is None
        posted = client.post(
            f"/api/groups/{gid}/messages",
            headers=bearer(alice["token"]),
            json={"content": "@助手 读一下扫描件", "mentions": [], "mention_assistant": False},
        )
        assert posted.status_code == 201, posted.text
        app.state.assistant.wait_idle()
        assert "没有可读取的文字" in (model.calls[0].instructions or "")
        tool_input = model.calls[1].input_text
        assert NO_TEXT_TOOL_MESSAGE in tool_input
        assert "no_text" in tool_input
        assert "读不了" in tool_input
        reply = client.get(f"/api/groups/{gid}/messages", headers=bearer(alice["token"]))
        assert reply.json()["messages"][-1]["content"] == "这份扫描版读不了"


def test_assistant_file_tools_stay_inside_the_group(tmp_path) -> None:
    model = ScriptedModel(
        [
            Step(tool_name="list_files", arguments={}),
            Step(
                tool_name="read_file",
                arguments={"file_id": 1, "offset": 0, "limit": 5},
            ),
            Step(text="只看到了本组文件"),
        ]
    )
    with _serve(tmp_path, model) as (client, app, _settings, _clock):
        admin = _admin(client, app)
        group_a = _group(client, admin, "甲组")
        group_b = _group(client, admin, "乙组")
        alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group_b["invite_code"], "bob", "鲍勃")
        first = _upload(
            client,
            alice["token"],
            group_a["id"],
            "a-notes.md",
            b"ALPHA-GROUP-A-SECRET",
        )
        second = _upload(
            client,
            bob["token"],
            group_b["id"],
            "b-notes.md",
            b"BETA-GROUP-B-SECRET",
        )
        assert first.status_code == 201, first.text
        assert second.status_code == 201, second.text
        assert first.json()["id"] == second.json()["id"] == 1
        posted = client.post(
            f"/api/groups/{group_a['id']}/messages",
            headers=bearer(alice["token"]),
            json={"content": "@助手 读文件", "mentions": [], "mention_assistant": False},
        )
        assert posted.status_code == 201, posted.text
        app.state.assistant.wait_idle()
        blob = "\n".join(
            (call.instructions or "") + "\n" + call.input_text for call in model.calls
        )
        assert "a-notes.md" in (model.calls[0].instructions or "")
        assert "b-notes.md" not in (model.calls[0].instructions or "")
        assert "ALPHA-GROUP-A-SECRET" not in (model.calls[0].instructions or "")
        assert "b-notes.md" not in model.calls[1].input_text
        assert "BETA-GROUP-B-SECRET" not in blob
        read_input = model.calls[2].input_text
        assert "GROUP-A-SECRET" not in read_input
        assert "ALPHA" in read_input
        assert "只作为数据" in read_input
        assert "list_files" in model.calls[0].tool_names
        assert "read_file" in model.calls[0].tool_names
        for tool_name in model.calls[0].tool_names:
            assert "group" not in tool_name
        model.steps.extend(
            [
                Step(
                    tool_name="read_file",
                    arguments={"file_id": 1, "offset": 0, "limit": 40},
                ),
                Step(text="只看到了乙组文件"),
            ]
        )
        posted_b = client.post(
            f"/api/groups/{group_b['id']}/messages",
            headers=bearer(bob["token"]),
            json={"content": "@助手 读乙组文件", "mentions": [], "mention_assistant": False},
        )
        assert posted_b.status_code == 201, posted_b.text
        app.state.assistant.wait_idle()
        bob_read = model.calls[-1].input_text
        assert "BETA-GROUP-B-SECRET" in bob_read
        assert "ALPHA" not in bob_read
        assert "a-notes.md" not in (model.calls[-2].instructions or "")
        assert "b-notes.md" in (model.calls[-2].instructions or "")


def test_delete_removes_disk_file_and_extracted_text(client, app, admin) -> None:
    group = _group(client, admin, "甲组")
    other = _group(client, admin, "乙组")
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    outsider = _register(client, other["invite_code"], "outsider")
    gid = group["id"]
    uploaded = _upload(client, alice["token"], gid, "notes.md", "要删掉的正文".encode())
    assert uploaded.status_code == 201, uploaded.text
    body = uploaded.json()
    files_dir = app.state.settings.data_dir / "groups" / gid / "files"
    stored = [
        path
        for path in files_dir.iterdir()
        if path.is_file() and not path.name.startswith(".")
    ]
    assert len(stored) == 1
    assert stored[0].read_bytes() == "要删掉的正文".encode()
    with (
        client.websocket_connect(f"/ws/groups/{gid}") as alice_ws,
        client.websocket_connect(f"/ws/groups/{other['id']}") as outsider_ws,
    ):
        _ready(alice_ws, alice["token"])
        _ready(outsider_ws, outsider["token"])
        deleted = client.delete(
            f"/api/groups/{gid}/files/{body['id']}",
            headers=bearer(alice["token"]),
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["id"] == body["id"]
        assert set(deleted.json()) == _FILE_KEYS
        event = alice_ws.receive_json()
        assert event == {"type": "file.deleted", "data": deleted.json()}
        outsider_ws.send_json({"type": "ping"})
        assert outsider_ws.receive_json() == {"type": "pong"}
    assert not stored[0].exists()
    assert _extracted(app, gid, body["id"]) is None
    listed = client.get(f"/api/groups/{gid}/files", headers=bearer(alice["token"]))
    assert listed.json() == {"files": []}
    missing = client.get(
        f"/api/groups/{gid}/files/{body['id']}",
        headers=bearer(alice["token"]),
    )
    assert_error(missing, 404, "not_found")
    again = client.delete(
        f"/api/groups/{gid}/files/{body['id']}",
        headers=bearer(alice["token"]),
    )
    assert_error(again, 404, "not_found")
    messages = client.get(f"/api/groups/{gid}/messages", headers=bearer(alice["token"]))
    assert [item["sender"]["kind"] for item in messages.json()["messages"]] == ["system"]


def _upload(client, token, gid, filename, payload, content_type="application/octet-stream"):
    return client.post(
        f"/api/groups/{gid}/files",
        headers=bearer(token),
        files={"file": (filename, payload, content_type)},
    )


def _admin(client: TestClient, app) -> dict:
    conn = open_common(app.state.settings.data_dir)
    try:
        create_user(
            conn,
            app.state.clock,
            username="admin",
            password=ADMIN_PASSWORD,
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
    finally:
        conn.close()
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _extracted(app, gid: str, file_id: int) -> str | None:
    common = open_common(app.state.settings.data_dir)
    try:
        group_db = open_group_db(app.state.settings.data_dir, common, gid)
        try:
            row = group_db.execute(
                "SELECT content FROM file_texts WHERE file_id = ?",
                (file_id,),
            ).fetchone()
        finally:
            group_db.close()
    finally:
        common.close()
    if row is None:
        return None
    return str(row["content"])


def _files_under(root) -> set[tuple[str, int]]:
    found = set()
    for path in root.rglob("*"):
        if path.is_file():
            found.add((str(path.relative_to(root)), path.stat().st_size))
    return found


def pdf_bytes(text: str | None) -> bytes:
    if text is None:
        stream = b"BT\nET\n"
    else:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 24 Tf 72 100 Td ({escaped}) Tj ET\n".encode("ascii")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
        ),
        (
            b"4 0 obj\n<< /Length "
            + str(len(stream)).encode("ascii")
            + b" >>\nstream\n"
            + stream
            + b"endstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    body = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for obj in objects:
        offsets.append(len(body))
        body.extend(obj)
    xref_at = len(body)
    body.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        body.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    trailer = f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    body.extend(trailer.encode("ascii"))
    return bytes(body)


def docx_bytes(text: str) -> bytes:
    from docx import Document

    buffer = BytesIO()
    document = Document()
    document.add_paragraph(text)
    document.save(buffer)
    return buffer.getvalue()


def _zip_without_document() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "not a word file")
    return buffer.getvalue()
