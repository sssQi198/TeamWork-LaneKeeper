"""Request bodies, plus the aware-datetime type later milestones should reuse."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from harness.timeutil import as_utc, parse_api_datetime
from harness.validate import (
    DISPLAY_NAME_MAX,
    EMAIL_MAX,
    GITHUB_LOGIN_MAX,
    GROUP_NAME_MAX,
    INVITE_CODE_MAX,
    MENTION_MAX,
    MESSAGE_RAW_MAX,
    PASSWORD_MAX,
    ROLE_MAX,
    TASK_DESCRIPTION_RAW_MAX,
    TASK_STATUS_MAX,
    TASK_TITLE_RAW_MAX,
    USERNAME_MAX,
)

_TIMESTAMP_MAX = 64


def _parse_aware(value: object) -> datetime:
    if isinstance(value, datetime):
        try:
            return as_utc(value)
        except ValueError as exc:
            raise ValueError("时间必须带时区偏移") from exc
    if isinstance(value, str):
        if len(value) > _TIMESTAMP_MAX:
            raise ValueError("时间必须是带时区偏移的 ISO 8601 字符串")
        try:
            return parse_api_datetime(value)
        except ValueError as exc:
            raise ValueError("时间必须是带时区偏移的 ISO 8601 字符串") from exc
    raise ValueError("时间必须是带时区偏移的 ISO 8601 字符串")


AwareDatetime = Annotated[datetime, BeforeValidator(_parse_aware)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterIn(_Strict):
    username: str = Field(max_length=USERNAME_MAX)
    password: str = Field(max_length=PASSWORD_MAX)
    display_name: str = Field(max_length=DISPLAY_NAME_MAX)
    invite_code: str | None = Field(default=None, max_length=INVITE_CODE_MAX)
    email: str | None = Field(default=None, max_length=EMAIL_MAX)


class LoginIn(_Strict):
    username: str | None = Field(default=None, max_length=USERNAME_MAX)
    email: str | None = Field(default=None, max_length=EMAIL_MAX)
    password: str = Field(max_length=PASSWORD_MAX)


class PatchMeIn(_Strict):
    display_name: str | None = Field(default=None, max_length=DISPLAY_NAME_MAX)
    github_login: str | None = Field(default=None, max_length=GITHUB_LOGIN_MAX)
    password: str | None = Field(default=None, max_length=PASSWORD_MAX)
    current_password: str | None = Field(default=None, max_length=PASSWORD_MAX)


class JoinIn(_Strict):
    invite_code: str = Field(max_length=INVITE_CODE_MAX)


class CreateGroupIn(_Strict):
    name: str = Field(max_length=GROUP_NAME_MAX)


class PatchGroupIn(_Strict):
    name: str | None = Field(default=None, max_length=GROUP_NAME_MAX)
    archived: bool | None = None


class PatchGroupLimitIn(_Strict):
    """Admin override. ``null`` clears the override and the global default applies.

    This is not a field on ``PATCH /api/groups/{gid}``. Teachers can archive
    there, and must not be able to change the token cap.
    """

    daily_token_limit: int | None


class CreateStaffIn(_Strict):
    username: str = Field(max_length=USERNAME_MAX)
    password: str = Field(max_length=PASSWORD_MAX)
    display_name: str = Field(max_length=DISPLAY_NAME_MAX)
    role: str = Field(max_length=ROLE_MAX)


class PatchUserIn(_Strict):
    disabled: bool | None = None
    role: str | None = Field(default=None, max_length=ROLE_MAX)
    password: str | None = Field(default=None, max_length=PASSWORD_MAX)
    display_name: str | None = Field(default=None, max_length=DISPLAY_NAME_MAX)


class CreateMessageIn(_Strict):
    content: str = Field(max_length=MESSAGE_RAW_MAX)
    mentions: list[int] = Field(max_length=MENTION_MAX)
    mention_assistant: bool


class CreateTaskIn(_Strict):
    title: str = Field(max_length=TASK_TITLE_RAW_MAX)
    description: str = Field(default="", max_length=TASK_DESCRIPTION_RAW_MAX)
    status: str = Field(default="todo", max_length=TASK_STATUS_MAX)
    assignee_id: int | None = None
    due_at: AwareDatetime | None = None


class PatchTaskIn(_Strict):
    title: str | None = Field(default=None, max_length=TASK_TITLE_RAW_MAX)
    description: str | None = Field(default=None, max_length=TASK_DESCRIPTION_RAW_MAX)
    assignee_id: int | None = None
    due_at: AwareDatetime | None = None


class PatchTaskStatusIn(_Strict):
    status: str = Field(max_length=TASK_STATUS_MAX)


class CreateReportIn(_Strict):
    kind: str = Field(max_length=16)
    period_start: AwareDatetime
    period_end: AwareDatetime


class PatchLlmIn(_Strict):
    """Change the shared model endpoint. The key is write-only.

    Omit ``api_key`` to leave the saved key alone. ``clear_api_key`` removes it.
    Sending both is rejected. ``provider`` is an empty string or ``deepseek``.
    """

    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=128)
    provider: str | None = Field(default=None, max_length=32)
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False


class PutGithubIn(_Strict):
    """Write a repository and, optionally, a group token.

    ``token`` is accepted and stored. It is never returned. Omit it to leave
    the saved token alone. ``clear_token`` removes it. Sending both is rejected.
    """

    repo: str | None = Field(default=None, max_length=200)
    token: str | None = Field(default=None, max_length=255)
    clear_token: bool = False
