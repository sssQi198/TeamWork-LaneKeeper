"""Process configuration from the environment and an optional ``.env`` file.

Every variable uses the ``HARNESS_`` prefix. Fields that M1 does not read
(model, GitHub, task editing) are still defined so later milestones can use
``settings`` directly.

``llm_api_key`` and ``github_token`` are ``SecretStr``. ``str(settings)``,
``repr(settings)``, f-strings, ``model_dump()``, and ``model_dump_json()``
never contain the plaintext. Read the plaintext only when constructing the
model client (M4) or the GitHub client (M8)::

    settings.llm_api_key.get_secret_value()
    settings.github_token.get_secret_value()

To ask whether a client can be built, use ``settings.llm_configured`` or
``settings.github_configured`` instead of reading the secret.

``llm_provider`` is optional. An empty string keeps the previous rule: base
URL, model name, and key must all be set. ``deepseek`` fills
``https://api.deepseek.com`` and ``deepseek-chat`` when the URL or model is
blank. The key is never filled in. ``resolve_llm`` is what the client and
``llm_configured`` both use, so a blank URL is not treated as ready unless
that default applies.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_serializer, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Tool-calling chat model. deepseek-reasoner does not fit this assistant.
DEEPSEEK_PROVIDER = "deepseek"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-chat"
_DEEPSEEK_HOST = "api.deepseek.com"
_PROVIDER_ERROR = "模型提供方目前只支持 deepseek"


@dataclass(frozen=True)
class LlmEndpoint:
    """Base URL and model after provider defaults and URL normalization."""

    base_url: str
    model: str


def normalize_provider(value: str | None) -> str:
    """Return ``""`` or ``deepseek``. Unknown text raises ``ValueError``."""
    if value is None:
        return ""
    text = value.strip()
    if text not in ("", DEEPSEEK_PROVIDER):
        raise ValueError(_PROVIDER_ERROR)
    return text


def normalize_chat_base_url(url: str) -> str:
    """Make a base URL the OpenAI SDK can join with ``/chat/completions``.

    Extra trailing slashes are removed. On ``api.deepseek.com`` a trailing
    ``/v1`` is removed as well, so the request is
    ``https://api.deepseek.com/chat/completions`` instead of a path with
    ``/v1`` glued on or repeated. The host is left as given.
    """
    text = url.strip()
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return text.rstrip("/")
    path = parts.path
    while path.endswith("/"):
        path = path[:-1]
    host = (parts.hostname or "").lower()
    if host == _DEEPSEEK_HOST and path == "/v1":
        path = ""
    if path == parts.path:
        return text
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _empty_secret() -> SecretStr:
    return SecretStr("")


_HHMM = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HARNESS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(default=Path("./data"))
    host: str = "127.0.0.1"
    port: int = 8000
    timezone: str = "UTC"
    cors_origins: str = ""
    # Website origin for email login and email registration. Empty disables
    # those calls (503 site_unconfigured). Trailing slashes are removed.
    # Username login does not use this and stays on the local password hash.
    site_origin: str = ""
    # Empty, or "deepseek". Defaults apply only for the latter, and only to
    # a blank base URL or model name. The API key stays explicit.
    llm_provider: str = ""
    llm_base_url: str = ""
    llm_api_key: SecretStr = Field(default_factory=_empty_secret)
    llm_model: str = ""
    assistant_name: str = "助手"
    daily_token_limit: int = 200_000
    allow_member_task_edit: bool = False
    github_token: SecretStr = Field(default_factory=_empty_secret)
    # M8. Groups are spread across this many minutes by ``stagger_offset``.
    github_poll_interval_minutes: int = 15
    # M5. Quiet hours and the weekly slot are interpreted in ``timezone``.
    # ``weekly_weekday`` is 0 (Monday) through 6 (Sunday).
    quiet_start: str = "23:00"
    quiet_end: str = "08:00"
    weekly_weekday: int = 6
    weekly_time: str = "20:00"
    proactive_daily_limit: int = 10
    weekly_stagger_minutes: int = 15
    report_chunk_messages: int = 40
    scheduler_interval_seconds: float = 60
    # M6. One upload cannot exceed this many bytes. Extracted text is capped
    # separately so a long PDF is not copied into every later read.
    file_max_bytes: int = 20 * 1024 * 1024
    file_text_max_chars: int = 100_000
    # M9. Whole HTTP request, judged from Content-Length only. Keep this above
    # file_max_bytes so a max-size upload still fits with multipart framing.
    request_max_bytes: int = 25 * 1024 * 1024

    @field_validator("data_dir", mode="before")
    @classmethod
    def _resolve_data_dir(cls, value: object) -> Path:
        text = str(value).strip()
        if not text:
            raise ValueError("数据目录不能为空")
        return Path(text).expanduser().resolve()

    @field_validator("host")
    @classmethod
    def _host_not_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("监听地址不能为空")
        return text

    @field_validator("port")
    @classmethod
    def _port_range(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("端口必须在 1 到 65535 之间")
        return value

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        text = value.strip()
        try:
            ZoneInfo(text)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"未知时区：{text}") from exc
        return text

    @field_validator("daily_token_limit")
    @classmethod
    def _token_limit(cls, value: int) -> int:
        if value < 1:
            raise ValueError("每日 token 上限必须大于 0")
        return value

    @field_validator("assistant_name")
    @classmethod
    def _assistant_name(cls, value: str) -> str:
        text = value.strip()
        if not text or len(text) > 32:
            raise ValueError("助手名称需为 1 到 32 个字符")
        return text

    @field_validator("llm_base_url", "llm_model", "cors_origins")
    @classmethod
    def _strip_optional(cls, value: str) -> str:
        return value.strip()

    @field_validator("site_origin")
    @classmethod
    def _site_origin(cls, value: str) -> str:
        text = value.strip().rstrip("/")
        if not text:
            return ""
        parts = urlsplit(text)
        if parts.scheme.lower() not in {"http", "https"} or parts.hostname is None:
            raise ValueError("网站地址需为 http 或 https")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("网站地址需为 http 或 https")
        return text

    @field_validator("llm_provider")
    @classmethod
    def _llm_provider(cls, value: str) -> str:
        return normalize_provider(value)

    @field_validator("quiet_start", "quiet_end", "weekly_time")
    @classmethod
    def _clock_time(cls, value: str) -> str:
        text = value.strip()
        if _HHMM.fullmatch(text) is None:
            raise ValueError("时间需为 HH:MM，例如 20:00")
        return text

    @field_validator("weekly_weekday")
    @classmethod
    def _weekday(cls, value: int) -> int:
        if not 0 <= value <= 6:
            raise ValueError("周报星期需为 0（周一）到 6（周日）")
        return value

    @field_validator("proactive_daily_limit")
    @classmethod
    def _proactive_limit(cls, value: int) -> int:
        if not 1 <= value <= 1000:
            raise ValueError("每日主动发言上限需在 1 到 1000 之间")
        return value

    @field_validator("weekly_stagger_minutes")
    @classmethod
    def _stagger(cls, value: int) -> int:
        if not 1 <= value <= 180:
            raise ValueError("周报错开分钟数需在 1 到 180 之间")
        return value

    @field_validator("report_chunk_messages")
    @classmethod
    def _chunk_messages(cls, value: int) -> int:
        if not 1 <= value <= 200:
            raise ValueError("报告分段条数需在 1 到 200 之间")
        return value

    @field_validator("scheduler_interval_seconds")
    @classmethod
    def _scheduler_interval(cls, value: float) -> float:
        if not 1 <= value <= 86_400:
            raise ValueError("定时检查间隔需在 1 到 86400 秒之间")
        return value

    @field_validator("file_max_bytes")
    @classmethod
    def _file_max_bytes(cls, value: int) -> int:
        if not 1 <= value <= 100 * 1024 * 1024:
            raise ValueError("文件大小上限需在 1 字节到 100MB 之间")
        return value

    @field_validator("request_max_bytes")
    @classmethod
    def _request_max_bytes(cls, value: int) -> int:
        if not 1 <= value <= 110 * 1024 * 1024:
            raise ValueError("请求体大小上限需在 1 字节到 110MB 之间")
        return value

    @field_validator("github_poll_interval_minutes")
    @classmethod
    def _github_poll_interval(cls, value: int) -> int:
        if not 1 <= value <= 1440:
            raise ValueError("GitHub 查询间隔需在 1 到 1440 分钟之间")
        return value

    @field_validator("file_text_max_chars")
    @classmethod
    def _file_text_max_chars(cls, value: int) -> int:
        if not 1 <= value <= 1_000_000:
            raise ValueError("文件文字上限需在 1 到 1000000 个字符之间")
        return value

    @field_validator("llm_api_key", "github_token", mode="before")
    @classmethod
    def _plain_secret(cls, value: object) -> str:
        if isinstance(value, SecretStr):
            return value.get_secret_value().strip()
        if value is None:
            return ""
        return str(value).strip()

    @field_serializer("llm_api_key", "github_token")
    def _serialize_secret(self, value: SecretStr) -> str:
        return "**********" if value.get_secret_value() else ""

    @property
    def timezone_is_explicit(self) -> bool:
        """True when ``HARNESS_TIMEZONE`` was set, not merely defaulted to UTC."""
        return "timezone" in self.model_fields_set

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def llm_configured(self) -> bool:
        """True when the effective URL and model are set and a key is present.

        DeepSeek may fill a blank URL and model. A missing key stays false.
        """
        endpoint = resolve_llm(self)
        return bool(endpoint.base_url and endpoint.model and self.llm_api_key.get_secret_value())

    @property
    def github_configured(self) -> bool:
        """True when the global read-only GitHub token is non-empty."""
        return bool(self.github_token.get_secret_value())

    def __repr__(self) -> str:
        return self._safe_text()

    def __str__(self) -> str:
        return self._safe_text()

    def _safe_text(self) -> str:
        parts: list[str] = []
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, SecretStr):
                value = "**********" if value.get_secret_value() else ""
            parts.append(f"{name}={value!r}")
        return "Settings(" + ", ".join(parts) + ")"


def resolve_llm(settings: Settings) -> LlmEndpoint:
    """Apply DeepSeek defaults when those fields are blank, then normalize the URL.

    An explicit base URL or model name wins over the defaults. This function
    does not read the API key and does not contact the network.
    """
    base_url = settings.llm_base_url
    model = settings.llm_model
    if settings.llm_provider == DEEPSEEK_PROVIDER:
        if not base_url:
            base_url = DEEPSEEK_BASE_URL
        if not model:
            model = DEEPSEEK_MODEL
    return LlmEndpoint(base_url=normalize_chat_base_url(base_url), model=model)
