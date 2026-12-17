"""Command line: ``serve``, ``create-admin``, ``check-llm``, and ``backup``."""

import argparse
import getpass
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from harness.app import create_app
from harness.assistant.check import check_llm
from harness.config import Settings
from harness.db.common import open_common
from harness.errors import ApiError, DatabaseError
from harness.services.accounts import create_user
from harness.services.backup import backup_site
from harness.timeutil import system_clock


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m harness",
        description="Harness 课程项目管理后端",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    serve_parser = subcommands.add_parser("serve", help="启动 HTTP 服务")
    serve_parser.add_argument("--host", help="监听地址，默认使用配置")
    serve_parser.add_argument("--port", type=int, help="监听端口，默认使用配置")

    admin_parser = subcommands.add_parser("create-admin", help="创建管理员账号")
    admin_parser.add_argument("--username", help="用户名，也可用环境变量 HARNESS_ADMIN_USERNAME")
    admin_parser.add_argument("--password", help="口令，也可用环境变量 HARNESS_ADMIN_PASSWORD")
    admin_parser.add_argument(
        "--display-name",
        help="显示名，也可用环境变量 HARNESS_ADMIN_DISPLAY_NAME",
    )
    subcommands.add_parser("check-llm", help="检查模型接口、密钥和工具调用")

    backup_parser = subcommands.add_parser("backup", help="备份公共库、小组库和上传的文件")
    backup_parser.add_argument("target", help="空的或不存在的目标目录")

    args = parser.parse_args(argv)
    try:
        settings = Settings()
    except ValidationError as exc:
        print(_config_error(exc), file=sys.stderr)
        return 1
    if args.command == "serve":
        return _serve(settings, args)
    if args.command == "create-admin":
        return _create_admin(settings, args)
    if args.command == "check-llm":
        return check_llm(settings)
    if args.command == "backup":
        return _backup(settings, args)
    print("未知命令", file=sys.stderr)
    return 2


def run_server(app, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(app, host=host, port=port)


def _serve(settings: Settings, args: argparse.Namespace) -> int:
    if args.host is not None:
        host = args.host.strip()
        if not host:
            print("监听地址不能为空", file=sys.stderr)
            return 1
        settings.host = host
    if args.port is not None:
        if not 1 <= args.port <= 65535:
            print("端口必须在 1 到 65535 之间", file=sys.stderr)
            return 1
        settings.port = args.port
    try:
        app = create_app(settings)
    except DatabaseError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    run_server(app, settings.host, settings.port)
    return 0


def _create_admin(settings: Settings, args: argparse.Namespace) -> int:
    username = args.username or os.environ.get("HARNESS_ADMIN_USERNAME")
    password = args.password or os.environ.get("HARNESS_ADMIN_PASSWORD")
    display_name = args.display_name or os.environ.get("HARNESS_ADMIN_DISPLAY_NAME")
    if not username:
        print(
            "请通过 --username 或环境变量 HARNESS_ADMIN_USERNAME 提供用户名",
            file=sys.stderr,
        )
        return 1
    if not password:
        password = _prompt_password()
        if password is None:
            return 1
    if not display_name:
        display_name = username
    conn = open_common(settings.data_dir)
    try:
        user = create_user(
            conn,
            system_clock,
            username=username,
            password=password,
            display_name=display_name,
            role="admin",
            allow_student=False,
        )
    except ApiError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(f"已创建管理员 {user['username']}")
    return 0


def _backup(settings: Settings, args: argparse.Namespace) -> int:
    try:
        result = backup_site(settings.data_dir, Path(args.target))
    except ApiError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except DatabaseError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except OSError:
        print("备份失败：无法写入目标目录", file=sys.stderr)
        return 1
    print(f"已备份 {result.groups} 个小组到 {result.target}")
    return 0


def _prompt_password() -> str | None:
    try:
        password = getpass.getpass("口令: ")
    except (EOFError, KeyboardInterrupt):
        print(
            "请通过 --password 或环境变量 HARNESS_ADMIN_PASSWORD 提供口令",
            file=sys.stderr,
        )
        return None
    if not password:
        print(
            "请通过 --password 或环境变量 HARNESS_ADMIN_PASSWORD 提供口令",
            file=sys.stderr,
        )
        return None
    return password


def _config_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors():
        location = ".".join(str(item) for item in error.get("loc", ())) or "配置"
        message = error.get("msg", "无效")
        parts.append(f"{location}: {message}")
    detail = "；".join(parts) if parts else "请检查环境变量"
    return f"配置无效：{detail}"


if __name__ == "__main__":
    raise SystemExit(main())
