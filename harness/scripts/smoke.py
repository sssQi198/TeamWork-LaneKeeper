"""Walk the main HTTP path against a temporary data directory.

Creates an admin with the real command, then logs in, creates a group,
registers with the invite code, posts one message, reads the task list, and
checks that a student cannot read the staff overview.

The model and the scheduler stay off. This script does not open a socket to
another machine. A failed check exits with status 1.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from harness.app import create_app
from harness.config import Settings

ROOT = Path(__file__).resolve().parents[1]
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "smoke-pass-1"
STUDENT_USERNAME = "smoke_student"
STUDENT_PASSWORD = "student-pass-1"


class SmokeFailure(Exception):
    """One smoke step did not match the current API."""


def main() -> int:
    try:
        _run()
    except SmokeFailure as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("冒烟检查通过")
    return 0


def _run() -> None:
    with tempfile.TemporaryDirectory(prefix="harness-smoke-") as temporary:
        data_dir = Path(temporary) / "data"
        _create_admin(data_dir)
        settings = Settings(
            data_dir=data_dir,
            timezone="UTC",
            llm_base_url="",
            llm_api_key="",
            llm_model="",
            github_token="",
            _env_file=None,
        )
        app = create_app(settings, scheduler_autostart=False)
        with TestClient(app) as client:
            _exercise(client)


def _create_admin(data_dir: Path) -> None:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("HARNESS_"):
            del env[key]
    env["HARNESS_DATA_DIR"] = str(data_dir)
    env["HARNESS_TIMEZONE"] = "UTC"
    env["HARNESS_ADMIN_USERNAME"] = ADMIN_USERNAME
    env["HARNESS_ADMIN_PASSWORD"] = ADMIN_PASSWORD
    env["HARNESS_ADMIN_DISPLAY_NAME"] = "管理员"
    env["HARNESS_LLM_BASE_URL"] = ""
    env["HARNESS_LLM_API_KEY"] = ""
    env["HARNESS_LLM_MODEL"] = ""
    env["HARNESS_GITHUB_TOKEN"] = ""
    completed = subprocess.run(
        [sys.executable, "-m", "harness", "create-admin"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise SmokeFailure(f"创建管理员失败：{detail}")
    if "已创建管理员" not in completed.stdout:
        raise SmokeFailure("创建管理员没有打印成功说明")


def _exercise(client: TestClient) -> None:
    admin = _json(
        client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        ),
        200,
        "管理员登录",
    )
    admin_headers = {"Authorization": f"Bearer {admin['token']}"}
    group = _json(
        client.post("/api/groups", headers=admin_headers, json={"name": "冒烟小组"}),
        201,
        "创建小组",
    )
    invite = group.get("invite_code")
    if not isinstance(invite, str) or not invite:
        raise SmokeFailure("创建小组没有返回邀请码")
    registered = _json(
        client.post(
            "/api/auth/register",
            json={
                "username": STUDENT_USERNAME,
                "password": STUDENT_PASSWORD,
                "display_name": "学生",
                "invite_code": invite,
            },
        ),
        201,
        "邀请码注册",
    )
    student_headers = {"Authorization": f"Bearer {registered['token']}"}
    gid = group["id"]
    message = _json(
        client.post(
            f"/api/groups/{gid}/messages",
            headers=student_headers,
            json={"content": "冒烟消息", "mentions": [], "mention_assistant": False},
        ),
        201,
        "发送消息",
    )
    if message.get("content") != "冒烟消息" or message.get("sender", {}).get("kind") != "user":
        raise SmokeFailure("发送消息的响应不是刚才那条用户消息")
    tasks = _json(
        client.get(f"/api/groups/{gid}/tasks", headers=student_headers),
        200,
        "读取任务列表",
    )
    if not isinstance(tasks.get("tasks"), list):
        raise SmokeFailure("任务列表缺少 tasks 数组")
    overview = client.get("/api/overview", headers=student_headers)
    if overview.status_code != 403:
        detail = overview.text[:300]
        raise SmokeFailure(f"学生读取总览应被拒绝，实际 {overview.status_code}：{detail}")
    body = overview.json()
    code = body.get("error", {}).get("code") if isinstance(body, dict) else None
    if code != "forbidden":
        raise SmokeFailure(f"学生读取总览的错误代码应为 forbidden，实际 {code}")


def _json(response, status: int, step: str) -> dict:
    if response.status_code != status:
        detail = response.text[:300]
        raise SmokeFailure(f"{step} 返回 {response.status_code}，期望 {status}：{detail}")
    body = response.json()
    if not isinstance(body, dict):
        raise SmokeFailure(f"{step} 的响应不是对象")
    return body


if __name__ == "__main__":
    raise SystemExit(main())
