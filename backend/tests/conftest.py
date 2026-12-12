from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import hash_password
from app.db.appdb import AppDB, User
from app.main import create_app

PASSWORD = "Correct-Horse-9-Battery"
_HASH = hash_password(PASSWORD)  # scrypt is deliberately slow; hash once per run


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        app_secret_key="test-secret-key-that-is-long-enough-123456",
        data_source="mock",
        app_db_url=f"sqlite:///{(tmp_path / 'app.db').as_posix()}",
        session_cookie_secure=False,
        rate_search_per_minute=1000,
        rate_view_per_minute=1000,
    )


@pytest.fixture()
def client(settings):
    app = create_app(settings)
    with TestClient(app, headers={"X-Requested-With": "c360"}) as c:
        db: AppDB = app.state.container.appdb
        with db.session() as s:
            for name, role in [("agent1", "agent"), ("agent2", "agent"), ("sup1", "supervisor"),
                               ("aud1", "auditor"), ("admin1", "admin"), ("root1", "super_admin")]:
                s.add(User(username=name, display_name=name.title(), role=role, password_hash=_HASH))
            s.commit()
        c.app_state = app.state  # type: ignore[attr-defined]
        yield c


def superadmin_login(client: TestClient, username: str = "root1") -> None:
    """Sign in to the Super Admin portal (its own cookie, Path=/api/superadmin)."""
    r = client.post("/api/superadmin/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text


def login(client: TestClient, username: str) -> None:
    r = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
