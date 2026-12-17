"""Fixtures. Each test gets its own data directory and a clock it can move."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from harness.app import create_app
from harness.config import Settings
from harness.db.common import open_common
from harness.services.accounts import create_user

ADMIN_PASSWORD = "adminpass1"


class MutableClock:
    def __init__(self) -> None:
        self.moment = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.moment

    def advance(self, **kwargs: float) -> None:
        self.moment += timedelta(**kwargs)


@pytest.fixture(autouse=True)
def clean_harness_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("HARNESS_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def clock() -> MutableClock:
    return MutableClock()


@pytest.fixture
def settings(tmp_path, clock: MutableClock) -> Settings:
    del clock
    return Settings(data_dir=tmp_path / "data", timezone="UTC", _env_file=None)


@pytest.fixture
def app(settings: Settings, clock: MutableClock):
    return create_app(settings, clock=clock.now, scheduler_autostart=False)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def admin(client: TestClient, app) -> dict:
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


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    return body
