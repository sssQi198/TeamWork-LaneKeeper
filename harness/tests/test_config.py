"""Configuration defaults, the timezone warning, and secret redaction."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from harness.api.schemas import AwareDatetime
from harness.app import create_app
from harness.config import Settings, resolve_llm
from harness.timeutil import format_utc, parse_api_datetime


def test_defaults_match_the_plan(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    settings = Settings(_env_file=None)
    assert settings.data_dir == (tmp_path / "data").resolve()
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.timezone == "UTC"
    assert settings.timezone_is_explicit is False
    assert settings.cors_origins == ""
    assert settings.cors_origin_list == []
    assert settings.site_origin == ""
    assert settings.llm_provider == ""
    assert settings.llm_base_url == ""
    assert settings.llm_api_key.get_secret_value() == ""
    assert settings.llm_model == ""
    assert settings.assistant_name == "助手"
    assert settings.daily_token_limit == 200_000
    assert settings.allow_member_task_edit is False
    assert settings.github_token.get_secret_value() == ""
    assert settings.llm_configured is False
    assert settings.github_configured is False
    assert settings.github_poll_interval_minutes == 15
    assert settings.quiet_start == "23:00"
    assert settings.quiet_end == "08:00"
    assert settings.weekly_weekday == 6
    assert settings.weekly_time == "20:00"
    assert settings.proactive_daily_limit == 10
    assert settings.weekly_stagger_minutes == 15
    assert settings.report_chunk_messages == 40
    assert settings.scheduler_interval_seconds == 60
    assert settings.file_max_bytes == 20 * 1024 * 1024
    assert settings.file_text_max_chars == 100_000
    assert settings.request_max_bytes == 25 * 1024 * 1024


def test_explicit_timezone_and_env_overrides(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setenv("HARNESS_ALLOW_MEMBER_TASK_EDIT", "true")
    monkeypatch.setenv("HARNESS_CORS_ORIGINS", "http://localhost:5173, http://127.0.0.1:5173")
    monkeypatch.setenv("HARNESS_DAILY_TOKEN_LIMIT", "1000")
    settings = Settings(_env_file=None)
    assert settings.timezone == "Asia/Shanghai"
    assert settings.timezone_is_explicit is True
    assert settings.allow_member_task_edit is True
    assert settings.cors_origin_list == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    assert settings.daily_token_limit == 1000


def test_dotenv_file_sets_timezone(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("HARNESS_TIMEZONE=Asia/Shanghai\n", encoding="utf-8")
    settings = Settings()
    assert settings.timezone == "Asia/Shanghai"
    assert settings.timezone_is_explicit is True


def test_site_origin_strips_slashes_and_rejects_other_schemes(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    blank = Settings(
        data_dir=tmp_path / "blank",
        timezone="UTC",
        site_origin="   ",
        _env_file=None,
    )
    assert blank.site_origin == ""
    trimmed = Settings(
        data_dir=tmp_path / "trim",
        timezone="UTC",
        site_origin="http://site.test/app/",
        _env_file=None,
    )
    assert trimmed.site_origin == "http://site.test/app"
    monkeypatch.setenv("HARNESS_SITE_ORIGIN", "http://site.test///")
    from_env = Settings(data_dir=tmp_path / "env", timezone="UTC", _env_file=None)
    assert from_env.site_origin == "http://site.test"
    with pytest.raises(ValidationError) as caught:
        Settings(
            data_dir=tmp_path / "bad",
            timezone="UTC",
            site_origin="ftp://site.test",
            _env_file=None,
        )
    assert "网站地址需为 http 或 https" in str(caught.value)


def test_unknown_timezone_raises(tmp_path) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(data_dir=tmp_path / "data", timezone="Not/AZone", _env_file=None)
    text = str(caught.value)
    assert "未知时区" in text or "Not/AZone" in text


def test_deepseek_defaults_need_a_key_and_do_not_replace_explicit_values(tmp_path) -> None:
    blank = Settings(
        data_dir=tmp_path / "blank",
        timezone="UTC",
        llm_provider="deepseek",
        _env_file=None,
    )
    assert blank.llm_base_url == ""
    assert blank.llm_model == ""
    assert blank.llm_configured is False
    resolved = resolve_llm(blank)
    assert resolved.base_url == "https://api.deepseek.com"
    assert resolved.model == "deepseek-chat"

    ready = Settings(
        data_dir=tmp_path / "ready",
        timezone="UTC",
        llm_provider=" deepseek ",
        llm_api_key="sk-test-not-real",
        _env_file=None,
    )
    assert ready.llm_provider == "deepseek"
    assert ready.llm_configured is True
    assert resolve_llm(ready).model == "deepseek-chat"

    explicit = Settings(
        data_dir=tmp_path / "explicit",
        timezone="UTC",
        llm_provider="deepseek",
        llm_base_url="https://proxy.example/v1/",
        llm_model="custom-model",
        llm_api_key="sk-test-not-real",
        _env_file=None,
    )
    kept = resolve_llm(explicit)
    assert kept.base_url == "https://proxy.example/v1"
    assert kept.model == "custom-model"

    slashes = resolve_llm(
        Settings(
            data_dir=tmp_path / "slashes",
            timezone="UTC",
            llm_base_url="https://api.deepseek.com/v1///",
            llm_model="deepseek-reasoner",
            llm_api_key="sk-test-not-real",
            _env_file=None,
        )
    )
    assert slashes.base_url == "https://api.deepseek.com"
    assert slashes.model == "deepseek-reasoner"


def test_unknown_llm_provider_is_rejected(tmp_path) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(
            data_dir=tmp_path / "data",
            timezone="UTC",
            llm_provider="openai",
            _env_file=None,
        )
    assert "模型提供方目前只支持 deepseek" in str(caught.value)


def test_repr_redacts_secrets(tmp_path) -> None:
    api_key = "sk-SECRET-KEY-123"
    github = "ghp_SECRET_TOKEN"
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        llm_base_url="http://127.0.0.1:9",
        llm_model="demo",
        llm_api_key=api_key,
        github_token=github,
        _env_file=None,
    )
    assert settings.llm_configured is True
    assert settings.github_configured is True
    assert settings.llm_api_key.get_secret_value() == api_key
    assert settings.github_token.get_secret_value() == github
    texts = (
        repr(settings),
        str(settings),
        f"{settings}",
        str(settings.model_dump()),
        settings.model_dump_json(),
    )
    for text in texts:
        assert api_key not in text
        assert github not in text
        assert "**********" in text


def test_startup_warns_when_timezone_is_missing(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    settings = Settings(data_dir=tmp_path / "data", _env_file=None)
    assert settings.timezone_is_explicit is False
    with TestClient(create_app(settings, scheduler_autostart=False)):
        pass
    assert "HARNESS_TIMEZONE" in capsys.readouterr().err


def test_startup_is_quiet_when_timezone_is_set(tmp_path, capsys) -> None:
    settings = Settings(data_dir=tmp_path / "data", timezone="UTC", _env_file=None)
    with TestClient(create_app(settings, scheduler_autostart=False)):
        pass
    assert "HARNESS_TIMEZONE" not in capsys.readouterr().err


def test_request_max_bytes_range(tmp_path) -> None:
    ceiling = 110 * 1024 * 1024
    allowed = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        request_max_bytes=ceiling,
        _env_file=None,
    )
    assert allowed.request_max_bytes == ceiling
    with pytest.raises(ValidationError):
        Settings(
            data_dir=tmp_path / "data",
            timezone="UTC",
            request_max_bytes=0,
            _env_file=None,
        )
    with pytest.raises(ValidationError):
        Settings(
            data_dir=tmp_path / "data",
            timezone="UTC",
            request_max_bytes=ceiling + 1,
            _env_file=None,
        )


def test_timestamps_require_an_offset() -> None:
    class Model(BaseModel):
        due: AwareDatetime

    with pytest.raises(ValidationError):
        Model(due="2026-12-02T09:45:00")
    parsed = Model(due="2026-12-02T17:45:00+08:00")
    assert parsed.due == datetime(2026, 12, 2, 9, 45, tzinfo=UTC)
    assert (
        format_utc(datetime(2026, 12, 2, 17, 45, tzinfo=timezone(timedelta(hours=8))))
        == "2026-12-02T09:45:00Z"
    )
    assert parse_api_datetime("2026-12-02T09:45:00Z") == datetime(
        2026, 12, 2, 9, 45, tzinfo=UTC
    )
    with pytest.raises(ValueError):
        format_utc(datetime(2026, 12, 2, 9, 45))
