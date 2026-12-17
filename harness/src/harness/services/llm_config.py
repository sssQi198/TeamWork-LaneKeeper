"""Shared model endpoint. Admins write it; responses never include the key.

Saved values live in ``common.db`` and override the environment on the next
start. The in-memory ``Settings`` object is updated immediately, so a run that
starts after the request uses the new endpoint. The key is read only when a
model client is built. Provider defaults are not written back here; callers
that need the effective URL use ``resolve_llm``.
"""

import sqlite3

from pydantic import SecretStr

from harness.config import Settings, normalize_provider
from harness.db.common import common_db_path, open_common
from harness.db.connection import transaction
from harness.errors import ApiError

_BASE_URL = "llm_base_url"
_MODEL = "llm_model"
_API_KEY = "llm_api_key"
_PROVIDER = "llm_provider"
_KEYS = (_BASE_URL, _MODEL, _API_KEY, _PROVIDER)


def apply_saved(settings: Settings, conn: sqlite3.Connection) -> None:
    """Copy stored overrides onto ``settings``. Missing rows keep the environment."""
    rows = conn.execute(
        "SELECT key, value FROM runtime_config WHERE key IN (?, ?, ?, ?)",
        _KEYS,
    ).fetchall()
    saved = {str(row["key"]): str(row["value"]) for row in rows}
    if _BASE_URL in saved:
        settings.llm_base_url = saved[_BASE_URL]
    if _MODEL in saved:
        settings.llm_model = saved[_MODEL]
    if _API_KEY in saved:
        settings.llm_api_key = SecretStr(saved[_API_KEY])
    if _PROVIDER in saved:
        _apply_provider(settings, saved[_PROVIDER])


def load_saved(settings: Settings) -> None:
    """Apply ``runtime_config`` when ``common.db`` already exists.

    A missing file means nothing was saved. This does not create a database
    and does not call the model. DeepSeek defaults are left to ``resolve_llm``.
    """
    if not common_db_path(settings.data_dir).is_file():
        return
    conn = open_common(settings.data_dir)
    try:
        apply_saved(settings, conn)
    finally:
        conn.close()


def public_view(settings: Settings) -> dict:
    """Fields an admin may see. The key itself is omitted.

    ``base_url`` and ``model`` are the saved strings, which may be empty when
    DeepSeek defaults will be used. ``configured`` follows ``resolve_llm``.
    """
    key = settings.llm_api_key.get_secret_value()
    return {
        "base_url": settings.llm_base_url,
        "model": settings.llm_model,
        "provider": settings.llm_provider,
        "api_key_set": bool(key),
        "configured": settings.llm_configured,
    }


def update_settings(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    fields_set: set[str],
    base_url: str | None,
    model: str | None,
    provider: str | None,
    api_key: str | None,
    clear_api_key: bool,
) -> dict:
    """Validate, store, and apply one admin change. The return value has no key."""
    if clear_api_key and "api_key" in fields_set and api_key is not None:
        raise ApiError(422, "validation_error", "不能同时提交新密钥和清除密钥")
    if not fields_set or fields_set <= {"clear_api_key"} and not clear_api_key:
        raise ApiError(422, "validation_error", "没有可更新的字段")

    changes: dict[str, str] = {}
    if "base_url" in fields_set:
        changes[_BASE_URL] = _check_base_url(base_url)
    if "model" in fields_set:
        changes[_MODEL] = _check_model(model)
    if "provider" in fields_set:
        changes[_PROVIDER] = _check_provider(provider)
    if clear_api_key:
        changes[_API_KEY] = ""
    elif "api_key" in fields_set:
        changes[_API_KEY] = _check_api_key(api_key)
    if not changes:
        raise ApiError(422, "validation_error", "没有可更新的字段")

    with transaction(conn):
        for key, value in changes.items():
            conn.execute(
                """
                INSERT INTO runtime_config (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
    apply_saved(settings, conn)
    return public_view(settings)


def _apply_provider(settings: Settings, value: str) -> None:
    """Store a known provider. An unrecognized saved value leaves the environment."""
    try:
        settings.llm_provider = normalize_provider(value)
    except ValueError:
        return


def _check_provider(value: str | None) -> str:
    try:
        return normalize_provider(value)
    except ValueError as exc:
        raise ApiError(422, "invalid_provider", str(exc)) from None


def _check_base_url(value: str | None) -> str:
    if value is None:
        return ""
    text = value.strip()
    if not text:
        return ""
    if any(char.isspace() or ord(char) < 32 for char in text):
        raise ApiError(422, "invalid_base_url", "接口地址不正确")
    if not text.startswith(("https://", "http://")) or len(text) > 500:
        raise ApiError(422, "invalid_base_url", "接口地址需以 http:// 或 https:// 开头")
    return text


def _check_model(value: str | None) -> str:
    if value is None:
        return ""
    text = value.strip()
    if not text:
        return ""
    if len(text) > 128 or any(ord(char) < 32 for char in text):
        raise ApiError(422, "invalid_model", "模型名不正确")
    return text


def _check_api_key(value: str | None) -> str:
    if value is None or not value.strip():
        raise ApiError(422, "invalid_api_key", "密钥不能为空")
    text = value.strip()
    if len(text) > 512 or any(char.isspace() or ord(char) < 32 for char in text):
        raise ApiError(422, "invalid_api_key", "密钥不正确")
    return text
