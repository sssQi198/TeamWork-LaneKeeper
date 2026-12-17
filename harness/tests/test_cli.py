"""``python -m harness`` serve, create-admin, and backup."""

import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from tests.scripted_model import ScriptedModel, Step

from harness.__main__ import main
from harness.app import create_app
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.services import tasks as task_service
from harness.services.accounts import create_user
from harness.services.groups import create_group


def test_module_help(tmp_path) -> None:
    env = _child_env(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "harness", "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "serve" in result.stdout
    assert "create-admin" in result.stdout
    assert "check-llm" in result.stdout
    assert "backup" in result.stdout


def test_create_admin_from_arguments_then_login(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    code = main(
        [
            "create-admin",
            "--username",
            "Admin",
            "--password",
            "adminpass1",
            "--display-name",
            "管理员",
        ]
    )
    assert code == 0
    assert main(["create-admin", "--username", "admin", "--password", "adminpass1"]) == 1
    settings = Settings(_env_file=None)
    with TestClient(create_app(settings, scheduler_autostart=False)) as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "adminpass1"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["user"]["role"] == "admin"
        assert "password_hash" not in response.text
        assert "scrypt$" not in response.text


def test_create_admin_reads_password_from_the_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setenv("HARNESS_ADMIN_PASSWORD", "adminpass1")
    monkeypatch.setenv("HARNESS_ADMIN_USERNAME", "root")
    assert main(["create-admin"]) == 0


def test_create_admin_prompts_when_password_is_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "adminpass1")
    assert main(["create-admin", "--username", "prompted"]) == 0


def test_create_admin_rejects_a_short_password(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    assert main(["create-admin", "--username", "admin", "--password", "short"]) == 1
    assert "8" in capsys.readouterr().err


def test_create_admin_subprocess_does_not_print_the_password(tmp_path) -> None:
    env = _child_env(tmp_path)
    env["HARNESS_ADMIN_PASSWORD"] = "adminpass1"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "harness",
            "create-admin",
            "--username",
            "cliadmin",
            "--display-name",
            "管理员",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "adminpass1" not in result.stdout
    assert "adminpass1" not in result.stderr
    assert "scrypt$" not in result.stdout
    assert "scrypt$" not in result.stderr


def test_serve_uses_the_port_override(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    captured: dict = {}

    def fake_run(app, host: str, port: int) -> None:
        captured["host"] = host
        captured["port"] = port
        captured["title"] = app.title

    monkeypatch.setattr("harness.__main__.run_server", fake_run)
    assert main(["serve", "--host", "127.0.0.1", "--port", "8765"]) == 0
    assert captured == {"host": "127.0.0.1", "port": 8765, "title": "Harness"}


def test_check_llm_reports_what_is_missing(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    assert main(["check-llm"]) == 1
    error = capsys.readouterr().err
    assert "模型还没有配置完整" in error
    assert "HARNESS_LLM_BASE_URL" in error
    assert "HARNESS_LLM_API_KEY" in error
    assert "HARNESS_LLM_MODEL" in error


def test_check_llm_does_not_print_a_partial_key(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setenv("HARNESS_LLM_API_KEY", "sk-SECRET-KEY")
    assert main(["check-llm"]) == 1
    captured = capsys.readouterr()
    assert "sk-SECRET-KEY" not in captured.out
    assert "sk-SECRET-KEY" not in captured.err
    assert "HARNESS_LLM_BASE_URL" in captured.err
    assert "HARNESS_LLM_MODEL" in captured.err
    assert "HARNESS_LLM_API_KEY" not in captured.err


def test_check_llm_confirms_a_tool_call_without_the_network(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setenv("HARNESS_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("HARNESS_LLM_API_KEY", "sk-SECRET-KEY")
    monkeypatch.setenv("HARNESS_LLM_MODEL", "demo-model")
    model = ScriptedModel(
        [
            Step(tool_name="ping", arguments={}),
            Step(text="ok"),
        ]
    )
    monkeypatch.setattr("harness.assistant.check.build_chat_model", lambda _settings: model)
    assert main(["check-llm"]) == 0
    captured = capsys.readouterr()
    assert "sk-SECRET-KEY" not in captured.out
    assert "sk-SECRET-KEY" not in captured.err
    assert "工具调用：已确认" in captured.out
    assert "demo-model" in captured.out
    assert "127.0.0.1:9" in captured.out
    assert model.calls
    assert model.calls[0].tool_names == ["ping"]


def test_check_llm_does_not_call_the_network_when_unconfigured(
    tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setenv("HARNESS_LLM_PROVIDER", "deepseek")

    def refuse_network(*_args, **_kwargs):
        raise AssertionError("check-llm tried to open a model client")

    monkeypatch.setattr("harness.assistant.model.AsyncOpenAI", refuse_network)
    monkeypatch.setattr("harness.assistant.check.build_chat_model", refuse_network)
    assert main(["check-llm"]) == 1
    error = capsys.readouterr().err
    assert "HARNESS_LLM_API_KEY" in error
    assert "HARNESS_LLM_BASE_URL" not in error
    assert "HARNESS_LLM_MODEL" not in error
    assert "sk-" not in error


def test_check_llm_applies_saved_config_then_deepseek_defaults(
    tmp_path, monkeypatch, capsys
) -> None:
    data = tmp_path / "data"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(data))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setenv("HARNESS_LLM_BASE_URL", "https://from-env.example/v1")
    monkeypatch.setenv("HARNESS_LLM_MODEL", "env-model")
    monkeypatch.setenv("HARNESS_LLM_API_KEY", "sk-env-key")
    conn = open_common(data)
    try:
        conn.executemany(
            "INSERT INTO runtime_config (key, value) VALUES (?, ?)",
            (
                ("llm_provider", "deepseek"),
                ("llm_base_url", ""),
                ("llm_model", ""),
                ("llm_api_key", "sk-saved-key"),
            ),
        )
    finally:
        conn.close()
    seen: dict[str, str] = {}

    def capture(settings):
        seen["provider"] = settings.llm_provider
        seen["base_url"] = settings.llm_base_url
        seen["model"] = settings.llm_model
        seen["key"] = settings.llm_api_key.get_secret_value()
        return ScriptedModel([Step(tool_name="ping", arguments={}), Step(text="ok")])

    monkeypatch.setattr("harness.assistant.check.build_chat_model", capture)
    assert main(["check-llm"]) == 0
    captured = capsys.readouterr()
    assert seen == {
        "provider": "deepseek",
        "base_url": "",
        "model": "",
        "key": "sk-saved-key",
    }
    assert "https://api.deepseek.com" in captured.out
    assert "deepseek-chat" in captured.out
    assert "from-env.example" not in captured.out
    assert "env-model" not in captured.out
    assert "sk-saved-key" not in captured.out
    assert "sk-env-key" not in captured.out
    assert "sk-saved-key" not in captured.err


def test_check_llm_keeps_an_explicit_url_and_model(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    monkeypatch.setenv("HARNESS_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("HARNESS_LLM_BASE_URL", "https://explicit.example/v1")
    monkeypatch.setenv("HARNESS_LLM_MODEL", "explicit-model")
    monkeypatch.setenv("HARNESS_LLM_API_KEY", "sk-explicit-key")
    model = ScriptedModel([Step(tool_name="ping", arguments={}), Step(text="ok")])
    monkeypatch.setattr("harness.assistant.check.build_chat_model", lambda _settings: model)
    assert main(["check-llm"]) == 0
    captured = capsys.readouterr()
    assert "https://explicit.example/v1" in captured.out
    assert "explicit-model" in captured.out
    assert "deepseek-chat" not in captured.out
    assert "api.deepseek.com" not in captured.out
    assert "sk-explicit-key" not in captured.out
    assert "sk-explicit-key" not in captured.err


def test_backup_command_reads_a_database_that_stays_open(tmp_path, monkeypatch, capsys) -> None:
    data = tmp_path / "data"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(data))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    settings = Settings(_env_file=None)
    common = open_common(settings.data_dir)
    try:
        common.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        common.execute("PRAGMA wal_autocheckpoint = 0")
        admin = create_user(
            common,
            _fixed_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        first = create_group(
            common,
            settings.data_dir,
            _fixed_clock,
            owner_id=admin["id"],
            role="admin",
            name="甲组",
        )
        second = create_group(
            common,
            settings.data_dir,
            _fixed_clock,
            owner_id=admin["id"],
            role="admin",
            name="乙组",
        )
        gid = first["id"]
        group_db = open_group_db(settings.data_dir, common, gid)
        try:
            group_db.execute("PRAGMA wal_autocheckpoint = 0")
            task_service.create_task(
                group_db,
                common,
                _fixed_clock,
                group_id=gid,
                actor_kind="assistant",
                actor_user_id=None,
                title="未检查点任务",
            )
            files = settings.data_dir / "groups" / gid / "files"
            (files / "note.txt").write_text("backup-file-body", encoding="utf-8")
            (files / ".partial").write_text("partial-body", encoding="utf-8")
            wal = settings.data_dir / "groups" / gid / "group.db-wal"
            assert wal.is_file()
            assert wal.stat().st_size > 0
            raw_group = tmp_path / "raw-group.db"
            shutil.copyfile(settings.data_dir / "groups" / gid / "group.db", raw_group)
            assert "未检查点任务" not in _titles(raw_group)
            raw_common = tmp_path / "raw-common.db"
            shutil.copyfile(settings.data_dir / "common.db", raw_common)
            assert "admin" not in _usernames(raw_common)
            target = tmp_path / "backup-out"
            assert main(["backup", str(target)]) == 0
            captured = capsys.readouterr()
            assert "已备份 2 个小组" in captured.out
            assert "adminpass1" not in captured.out
            assert "adminpass1" not in captured.err
            assert "scrypt$" not in captured.out
            assert "scrypt$" not in captured.err
            assert "password_hash" not in captured.out
            assert "backup-file-body" not in captured.out
            assert "未检查点任务" in _titles(target / "groups" / gid / "group.db")
            assert (target / "groups" / gid / "files" / "note.txt").read_text(
                encoding="utf-8"
            ) == "backup-file-body"
            assert not (target / "groups" / gid / "files" / ".partial").exists()
            assert not (target / "common.db-wal").exists()
            assert not (target / "groups" / gid / "group.db-wal").exists()
            backed_common = sqlite3.connect(target / "common.db")
            try:
                assert backed_common.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                names = {
                    row[0]
                    for row in backed_common.execute("SELECT username FROM users")
                }
                assert names == {"admin"}
                groups = {
                    row[0] for row in backed_common.execute("SELECT name FROM groups")
                }
                assert groups == {"甲组", "乙组"}
            finally:
                backed_common.close()
            other = sqlite3.connect(target / "groups" / second["id"] / "group.db")
            try:
                assert other.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            finally:
                other.close()
        finally:
            group_db.close()
    finally:
        common.close()


def test_backup_command_rejects_unsafe_targets(tmp_path, monkeypatch, capsys) -> None:
    data = tmp_path / "data"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_DATA_DIR", str(data))
    monkeypatch.setenv("HARNESS_TIMEZONE", "UTC")
    filled = tmp_path / "filled"
    filled.mkdir()
    (filled / "keep.txt").write_text("keep", encoding="utf-8")
    assert main(["backup", str(filled)]) == 1
    assert "不是空的" in capsys.readouterr().err
    assert (filled / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (filled / "common.db").exists()

    target_file = tmp_path / "not-a-dir"
    target_file.write_text("x", encoding="utf-8")
    assert main(["backup", str(target_file)]) == 1
    assert "不是目录" in capsys.readouterr().err

    assert main(["backup", str(data / "nested")]) == 1
    assert "数据目录" in capsys.readouterr().err
    assert not (data / "nested").exists()

    assert main(["backup", str(tmp_path / "missing" / "out")]) == 1
    assert "上级不存在" in capsys.readouterr().err

    assert main(["backup", "   "]) == 1
    assert "请提供目标目录" in capsys.readouterr().err


def _fixed_clock() -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC)


def _titles(path: Path) -> list[str]:
    return _column(path, "SELECT title FROM tasks")


def _usernames(path: Path) -> list[str]:
    return _column(path, "SELECT username FROM users")


def _column(path: Path, sql: str) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        try:
            rows = conn.execute(sql).fetchall()
        except sqlite3.OperationalError:
            return []
        return [row[0] for row in rows]
    finally:
        conn.close()


def _child_env(tmp_path) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("HARNESS_"):
            del env[key]
    env["HARNESS_DATA_DIR"] = str(tmp_path / "data")
    env["HARNESS_TIMEZONE"] = "UTC"
    return env
