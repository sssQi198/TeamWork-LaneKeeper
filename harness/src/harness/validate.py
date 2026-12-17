"""Input checks shared by the HTTP API and the CLI. Messages are Chinese."""

import re
import unicodedata
from pathlib import PurePosixPath, PureWindowsPath

from harness.errors import ApiError

USERNAME_MAX = 32
EMAIL_MAX = 254
PASSWORD_MAX = 128
DISPLAY_NAME_MAX = 64
GROUP_NAME_MAX = 80
INVITE_CODE_MAX = 32
GITHUB_LOGIN_MAX = 39
ROLE_MAX = 16
MESSAGE_MAX = 4000
# Hard cap on the raw JSON string, including surrounding whitespace that
# ``check_message_content`` strips before applying ``MESSAGE_MAX``.
MESSAGE_RAW_MAX = 4096
MENTION_MAX = 100
TASK_TITLE_MAX = 200
# Room for surrounding whitespace that ``check_task_title`` strips.
TASK_TITLE_RAW_MAX = 256
TASK_DESCRIPTION_MAX = 4000
TASK_DESCRIPTION_RAW_MAX = 4096
TASK_STATUS_MAX = 16
FILENAME_MAX = 200
# Per-group override of the process-wide daily token limit. ``None`` means
# "use the default". The upper bound stays inside a signed 32-bit integer.
MAX_DAILY_TOKEN_LIMIT = 2_000_000_000

_USERNAME = re.compile(r"^[a-z0-9_]{3,32}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_GITHUB = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_INVITE = re.compile(r"^[A-Z0-9]{8,32}$")
_ROLES = frozenset({"admin", "teacher", "ta", "student"})
_STAFF_ROLES = frozenset({"admin", "teacher", "ta"})
_TASK_STATUSES = frozenset({"todo", "doing", "done"})
_MIN_PASSWORD = 8
# Bidirectional overrides and isolates. These are format characters, but they
# must be rejected even when the rest of the name is visible.
_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
# Removed only when deciding whether any visible character remains. U+200D
# (ZWJ) is in Cf and is allowed inside emoji sequences.
_INVISIBLE = frozenset({"Cf", "Zs", "Zl", "Zp"})


def check_username(raw: str) -> str:
    username = raw.strip().lower()
    if _USERNAME.fullmatch(username) is None:
        raise ApiError(422, "invalid_username", "用户名需为 3 到 32 位字母、数字或下划线")
    return username


def check_email(raw: str) -> str:
    """Trim, lowercase, and require a single ``@`` plus a dot in the domain."""
    email = raw.strip().lower()
    if (
        not email
        or "\x00" in email
        or len(email) > EMAIL_MAX
        or _EMAIL.fullmatch(email) is None
    ):
        raise ApiError(422, "validation_error", "邮箱格式不对")
    return email


def check_password(raw: str) -> str:
    if "\x00" in raw or len(raw) > PASSWORD_MAX:
        raise ApiError(422, "invalid_password", "口令长度需在 8 到 128 位之间")
    if len(raw) < _MIN_PASSWORD:
        raise ApiError(422, "password_too_short", "口令至少需要 8 位")
    return raw


def check_display_name(raw: str) -> str:
    return _check_name(
        raw,
        code="invalid_display_name",
        max_len=DISPLAY_NAME_MAX,
        label="显示名",
    )


def check_daily_token_limit(value: int | None) -> int | None:
    """A positive per-group override, or ``None`` to use the global default."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(422, "validation_error", "每日 token 上限必须是正整数或 null")
    if not 1 <= value <= MAX_DAILY_TOKEN_LIMIT:
        raise ApiError(422, "validation_error", "每日 token 上限必须是正整数或 null")
    return value


def check_group_name(raw: str) -> str:
    return _check_name(
        raw,
        code="invalid_group_name",
        max_len=GROUP_NAME_MAX,
        label="小组名称",
    )


def check_github_login(raw: str | None) -> str | None:
    if raw is None:
        return None
    login = raw.strip()
    if not login:
        return None
    if _GITHUB.fullmatch(login) is None:
        raise ApiError(422, "invalid_github_login", "GitHub 用户名不正确")
    return login


def check_role(raw: str, *, allow_student: bool) -> str:
    if raw not in _ROLES:
        raise ApiError(422, "invalid_role", "角色必须是 admin、teacher、ta 或 student 之一")
    if not allow_student and raw not in _STAFF_ROLES:
        raise ApiError(422, "invalid_role", "只能创建教职账号（admin、teacher、ta）")
    return raw


def check_message_content(raw: str) -> str:
    """Strip surrounding whitespace. Empty text and over-long text are rejected.

    Newlines inside the message are kept. A NUL byte is rejected because it
    cannot be shown safely. The 4000-character limit applies after stripping.
    """
    if "\x00" in raw:
        raise ApiError(422, "invalid_content", "消息内容不能包含空字符")
    text = raw.strip()
    if not text:
        raise ApiError(422, "invalid_content", "消息内容不能为空")
    if len(text) > MESSAGE_MAX:
        raise ApiError(422, "invalid_content", "消息内容最长 4000 个字符")
    return text


def check_task_title(raw: str) -> str:
    """Strip the title and apply the same visible-character rules as a display name."""
    if not isinstance(raw, str):
        raise ApiError(
            422,
            "invalid_title",
            f"任务标题需为 1 到 {TASK_TITLE_MAX} 位，且不能包含控制字符或文字方向控制字符",
        )
    return _check_name(
        raw,
        code="invalid_title",
        max_len=TASK_TITLE_MAX,
        label="任务标题",
    )


def check_task_description(raw: str) -> str:
    """Allow an empty description. Keep internal newlines. Reject a NUL byte."""
    if not isinstance(raw, str):
        raise ApiError(422, "invalid_description", "任务说明必须是字符串")
    if "\x00" in raw:
        raise ApiError(422, "invalid_description", "任务说明不能包含空字符")
    text = raw.strip()
    if len(text) > TASK_DESCRIPTION_MAX:
        raise ApiError(
            422,
            "invalid_description",
            f"任务说明最长 {TASK_DESCRIPTION_MAX} 个字符",
        )
    return text


def check_task_status(raw: str) -> str:
    if not isinstance(raw, str) or raw not in _TASK_STATUSES:
        raise ApiError(422, "invalid_status", "状态必须是 todo、doing 或 done")
    return raw


def check_upload_filename(raw: str) -> str:
    """Accept a single file name. Reject paths, controls, and blank names.

    The stored display name is the stripped value. Callers still have to
    check the extension. A name that contains a separator or a parent segment
    is a path, even when the rest of the characters would be a legal label.
    """
    if not isinstance(raw, str) or "\x00" in raw:
        raise ApiError(422, "invalid_filename", "文件名不能包含控制字符或文字方向控制字符")
    if len(raw) > FILENAME_MAX + 32:
        raise ApiError(422, "invalid_filename", f"文件名最长 {FILENAME_MAX} 个字符")
    name = raw.strip()
    if not name:
        raise ApiError(422, "invalid_filename", "请选择要上传的文件")
    if (
        name in {".", ".."}
        or "/" in name
        or "\\" in name
        or PurePosixPath(name).name != name
        or PureWindowsPath(name).name != name
    ):
        raise ApiError(422, "invalid_filename", "文件名不能包含路径")
    return _check_name(name, code="invalid_filename", max_len=FILENAME_MAX, label="文件名")


def normalize_invite_code(raw: str) -> str | None:
    code = raw.strip().upper()
    if _INVITE.fullmatch(code) is None:
        return None
    return code


def _check_name(raw: str, *, code: str, max_len: int, label: str) -> str:
    name = raw.strip()
    if not name or len(name) > max_len:
        raise ApiError(
            422,
            code,
            f"{label}需为 1 到 {max_len} 位，且不能包含控制字符或文字方向控制字符",
        )
    for char in name:
        if unicodedata.category(char) == "Cc" or char in _BIDI:
            raise ApiError(422, code, f"{label}不能包含控制字符或文字方向控制字符")
    visible = [
        char
        for char in name
        if unicodedata.category(char) not in _INVISIBLE and not char.isspace()
    ]
    if not visible:
        raise ApiError(422, code, f"{label}至少要包含一个可见字符")
    return name
