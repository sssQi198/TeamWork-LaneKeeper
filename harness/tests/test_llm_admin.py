"""Admins can change the shared model endpoint. The key is never returned."""

import asyncio

from fastapi.testclient import TestClient
from tests.conftest import ADMIN_PASSWORD, assert_error, bearer

from harness.app import create_app
from harness.assistant.model import build_chat_model, close_chat_model
from harness.config import Settings


def test_only_an_admin_can_change_the_model_endpoint(client: TestClient, admin: dict, app) -> None:
    secret = "sk-admin-secret-value"
    denied = client.get("/api/admin/llm")
    assert_error(denied, 401, "unauthorized")

    created = client.post(
        "/api/admin/users",
        headers=bearer(admin["token"]),
        json={
            "username": "teacher1",
            "password": "teacher-pw-1",
            "display_name": "老师",
            "role": "teacher",
        },
    )
    assert created.status_code == 201, created.text
    teacher = client.post(
        "/api/auth/login",
        json={"username": "teacher1", "password": "teacher-pw-1"},
    ).json()["token"]
    assert_error(
        client.patch(
            "/api/admin/llm",
            headers=bearer(teacher),
            json={"base_url": "https://example.invalid/v1"},
        ),
        403,
        "forbidden",
    )

    empty = client.get("/api/admin/llm", headers=bearer(admin["token"]))
    assert empty.status_code == 200
    assert empty.json() == {
        "base_url": "",
        "model": "",
        "provider": "",
        "api_key_set": False,
        "configured": False,
    }
    assert empty.headers["cache-control"] == "no-store"

    saved = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={
            "base_url": "https://example.invalid/v1",
            "model": "demo-model",
            "api_key": secret,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json() == {
        "base_url": "https://example.invalid/v1",
        "model": "demo-model",
        "provider": "",
        "api_key_set": True,
        "configured": True,
    }
    assert secret not in saved.text
    assert app.state.settings.llm_configured is True
    assert app.state.settings.llm_api_key.get_secret_value() == secret
    assert secret not in repr(app.state.settings)

    kept = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={"model": "other-model"},
    )
    assert kept.json()["model"] == "other-model"
    assert kept.json()["api_key_set"] is True
    assert app.state.settings.llm_api_key.get_secret_value() == secret

    assert_error(
        client.patch(
            "/api/admin/llm",
            headers=bearer(admin["token"]),
            json={"api_key": "sk-new", "clear_api_key": True},
        ),
        422,
        "validation_error",
    )
    assert_error(
        client.patch(
            "/api/admin/llm",
            headers=bearer(admin["token"]),
            json={"base_url": "ftp://example.invalid/v1"},
        ),
        422,
        "invalid_base_url",
    )

    cleared = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={"clear_api_key": True},
    )
    assert cleared.json()["api_key_set"] is False
    assert cleared.json()["configured"] is False
    assert app.state.settings.llm_api_key.get_secret_value() == ""


def test_saved_model_endpoint_overrides_the_environment(tmp_path) -> None:
    data = tmp_path / "data"
    first = Settings(
        data_dir=data,
        timezone="UTC",
        llm_base_url="https://from-env.example/v1",
        llm_model="env-model",
        llm_api_key="sk-from-env",
        _env_file=None,
    )
    with TestClient(create_app(first, scheduler_autostart=False)) as client:
        from harness.db.common import open_common
        from harness.services.accounts import create_user

        conn = open_common(data)
        try:
            create_user(
                conn,
                client.app.state.clock,
                username="admin",
                password=ADMIN_PASSWORD,
                display_name="管理员",
                role="admin",
                allow_student=False,
            )
        finally:
            conn.close()
        token = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        ).json()["token"]
        response = client.patch(
            "/api/admin/llm",
            headers=bearer(token),
            json={"model": "saved-model", "api_key": "sk-saved-key"},
        )
        assert response.status_code == 200, response.text

    restarted = Settings(
        data_dir=data,
        timezone="UTC",
        llm_base_url="https://from-env.example/v1",
        llm_model="env-model",
        llm_api_key="sk-from-env",
        _env_file=None,
    )
    with TestClient(create_app(restarted, scheduler_autostart=False)) as client:
        assert client.app.state.settings.llm_model == "saved-model"
        assert client.app.state.settings.llm_base_url == "https://from-env.example/v1"
        assert client.app.state.settings.llm_api_key.get_secret_value() == "sk-saved-key"
        token = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        ).json()["token"]
        body = client.get("/api/admin/llm", headers=bearer(token)).json()
        assert body["model"] == "saved-model"
        assert body["provider"] == ""
        assert body["api_key_set"] is True
        assert "sk-saved-key" not in client.get("/api/admin/llm", headers=bearer(token)).text


def test_admin_can_select_deepseek_without_echoing_the_key(client, admin, app) -> None:
    secret = "sk-admin-deepseek-value"
    missing_key = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={"provider": "deepseek"},
    )
    assert missing_key.status_code == 200, missing_key.text
    assert missing_key.json() == {
        "base_url": "",
        "model": "",
        "provider": "deepseek",
        "api_key_set": False,
        "configured": False,
    }
    assert app.state.settings.llm_configured is False

    saved = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={"provider": "deepseek", "api_key": secret},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body == {
        "base_url": "",
        "model": "",
        "provider": "deepseek",
        "api_key_set": True,
        "configured": True,
    }
    assert "api_key" not in body
    assert secret not in saved.text
    assert app.state.settings.llm_api_key.get_secret_value() == secret
    _assert_client_target(app.state.settings, "https://api.deepseek.com", "deepseek-chat")

    explicit = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={
            "base_url": "https://proxy.example/v1/",
            "model": "custom-model",
        },
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["provider"] == "deepseek"
    assert explicit.json()["base_url"] == "https://proxy.example/v1/"
    assert explicit.json()["model"] == "custom-model"
    assert explicit.json()["api_key_set"] is True
    assert secret not in explicit.text
    _assert_client_target(app.state.settings, "https://proxy.example/v1", "custom-model")

    refused = client.patch(
        "/api/admin/llm",
        headers=bearer(admin["token"]),
        json={"provider": "openai", "base_url": "https://should-not-stick.example/v1"},
    )
    assert_error(refused, 422, "invalid_provider")
    assert refused.json()["error"]["message"] == "模型提供方目前只支持 deepseek"
    assert "openai" not in refused.text
    assert app.state.settings.llm_provider == "deepseek"
    assert app.state.settings.llm_base_url == "https://proxy.example/v1/"
    assert secret not in refused.text


def test_saved_deepseek_provider_overrides_the_environment(tmp_path) -> None:
    data = tmp_path / "data"
    secret = "sk-saved-deepseek"
    first = Settings(
        data_dir=data,
        timezone="UTC",
        llm_base_url="https://from-env.example/v1",
        llm_model="env-model",
        llm_api_key="sk-from-env",
        _env_file=None,
    )
    with TestClient(create_app(first, scheduler_autostart=False)) as client:
        from harness.db.common import open_common
        from harness.services.accounts import create_user

        conn = open_common(data)
        try:
            create_user(
                conn,
                client.app.state.clock,
                username="admin",
                password=ADMIN_PASSWORD,
                display_name="管理员",
                role="admin",
                allow_student=False,
            )
        finally:
            conn.close()
        token = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        ).json()["token"]
        saved = client.patch(
            "/api/admin/llm",
            headers=bearer(token),
            json={
                "provider": "deepseek",
                "base_url": "",
                "model": "",
                "api_key": secret,
            },
        )
        assert saved.status_code == 200, saved.text
        assert secret not in saved.text

    restarted = Settings(
        data_dir=data,
        timezone="UTC",
        llm_base_url="https://from-env.example/v1",
        llm_model="env-model",
        llm_api_key="sk-from-env",
        _env_file=None,
    )
    with TestClient(create_app(restarted, scheduler_autostart=False)) as client:
        settings = client.app.state.settings
        assert settings.llm_provider == "deepseek"
        assert settings.llm_base_url == ""
        assert settings.llm_model == ""
        assert settings.llm_api_key.get_secret_value() == secret
        assert settings.llm_configured is True
        _assert_client_target(settings, "https://api.deepseek.com", "deepseek-chat")
        token = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        ).json()["token"]
        shown = client.get("/api/admin/llm", headers=bearer(token))
        assert shown.json()["provider"] == "deepseek"
        assert shown.json()["base_url"] == ""
        assert shown.json()["configured"] is True
        assert secret not in shown.text


def _assert_client_target(settings: Settings, base_url: str, model_name: str) -> None:
    model = build_chat_model(settings)
    try:
        assert model.model == model_name
        assert str(model._client.base_url).rstrip("/") == base_url
        prepared = str(model._client._prepare_url("/chat/completions"))
        assert prepared == f"{base_url}/chat/completions"
    finally:
        asyncio.run(close_chat_model(model))
