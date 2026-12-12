"""Customer360 (external) authentication: the main app login verifies auditors against the business DB's
`users` table by employee code + bcrypt (Laravel `$2y$`) and provisions a local c360_users mirror."""
from __future__ import annotations

import bcrypt
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.errors import ApiError
from app.db.appdb import AppDB, User
from app.services.auth import EXTERNAL_PASSWORD_HASH, AuthService


def _laravel_hash(password: str) -> str:
    """A bcrypt hash with Laravel's `$2y$` prefix (Python's bcrypt emits `$2b$`; they're compatible)."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).replace(b"$2b$", b"$2y$", 1).decode()


QA_PASSWORD = "Supriya#2026"


def _users_table() -> list[dict]:
    return [
        {"id": 42, "name": "Supriya Bhargude", "employee_code": "CNTR0688", "alias": "QA002",
         "ozonetel_agent_id": "OZ42", "password": _laravel_hash(QA_PASSWORD),
         "user_type": "quality_analyst", "is_active": 1, "is_deleted": 0},
        {"id": 43, "name": "Field Person", "employee_code": "CNTR0100", "alias": "FA001",
         "ozonetel_agent_id": None, "password": _laravel_hash("Field#2026"),
         "user_type": "field_agent", "is_active": 1, "is_deleted": 0},
        {"id": 44, "name": "Gone Analyst", "employee_code": "CNTR0200", "alias": "QA009",
         "ozonetel_agent_id": None, "password": _laravel_hash("Gone#2026xx"),
         "user_type": "quality_analyst", "is_active": 1, "is_deleted": 1},
    ]


def _reader(rows: list[dict]):
    def read(sql: str, params=None):  # noqa: ANN001
        # MySQL users.employee_code is case-insensitive (utf8mb4_unicode_ci); mirror that here.
        code = ((params or {}).get("employee_code") or "").lower()
        return [r for r in rows if (r["employee_code"] or "").lower() == code][:1]
    return read


def _service(tmp_path, rows=None, **overrides) -> AuthService:
    s = Settings(_env_file=None, app_secret_key="x" * 40, data_source="mock",
                 app_db_url=f"sqlite:///{(tmp_path / 'app.db').as_posix()}", **overrides)
    db = AppDB(s.app_db_url)
    db.create_all()
    return AuthService(db, s, c360_reader=_reader(_users_table() if rows is None else rows))


def test_valid_employee_code_provisions_qa_auditor_mirror(tmp_path):
    auth = _service(tmp_path)
    user = auth.authenticate("CNTR0688", QA_PASSWORD, portal="app")
    assert user.username == "cntr0688" and user.role == "qa_auditor"
    assert user.display_name == "Supriya Bhargude"
    assert user.password_hash == EXTERNAL_PASSWORD_HASH  # never a usable local password
    assert user.last_login_at is not None
    # A second login reuses the same mirror row (idempotent provisioning).
    again = auth.authenticate("cntr0688", QA_PASSWORD, portal="app")  # lowercase input also works
    assert again.id == user.id
    with auth.db.session() as ses:
        assert ses.scalar(select(User).where(User.username == "cntr0688")) is not None


def test_wrong_password_is_rejected(tmp_path):
    auth = _service(tmp_path)
    with pytest.raises(ApiError) as e:
        auth.authenticate("CNTR0688", "wrong-password", portal="app")
    assert e.value.status == 401 and e.value.code == "invalid_credentials"


def test_disallowed_user_type_is_rejected_even_with_correct_password(tmp_path):
    auth = _service(tmp_path)
    with pytest.raises(ApiError) as e:
        auth.authenticate("CNTR0100", "Field#2026", portal="app")  # correct pw, but field_agent
    assert e.value.status == 401 and e.value.code == "invalid_credentials"


def test_deleted_user_is_rejected(tmp_path):
    auth = _service(tmp_path)
    with pytest.raises(ApiError):
        auth.authenticate("CNTR0200", "Gone#2026xx", portal="app")


def test_unknown_employee_code_is_rejected(tmp_path):
    auth = _service(tmp_path)
    with pytest.raises(ApiError) as e:
        auth.authenticate("NOPE", "whatever12345", portal="app")
    assert e.value.status == 401


def test_lockout_after_repeated_failures_on_known_employee_code(tmp_path):
    auth = _service(tmp_path, login_max_failures=3, login_lockout_minutes=15)
    auth.authenticate("CNTR0688", QA_PASSWORD, portal="app")  # provision the mirror first
    for _ in range(3):
        with pytest.raises(ApiError):
            auth.authenticate("CNTR0688", "bad-password", portal="app")
    # Now locked: even the CORRECT password is refused with account_locked.
    with pytest.raises(ApiError) as e:
        auth.authenticate("CNTR0688", QA_PASSWORD, portal="app")
    assert e.value.status == 429 and e.value.code == "account_locked"


def test_external_disabled_falls_back_to_local(tmp_path):
    auth = _service(tmp_path, external_auth_enabled=False)
    # No local user exists, so this must be a normal local 'invalid_credentials', not external.
    with pytest.raises(ApiError) as e:
        auth.authenticate("CNTR0688", QA_PASSWORD, portal="app")
    assert e.value.status == 401 and e.value.code == "invalid_credentials"


def test_db_outage_returns_503_not_wrong_password(tmp_path):
    """When the business DB / SSH tunnel is down, login must surface a truthful 503, not a misleading
    401 that looks like a wrong password."""
    from app.core.errors import DataSourceUnavailable

    def _dead_reader(sql, params=None):  # noqa: ANN001
        raise DataSourceUnavailable()

    s = Settings(_env_file=None, app_secret_key="x" * 40, data_source="mock",
                 app_db_url=f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    db = AppDB(s.app_db_url)
    db.create_all()
    auth = AuthService(db, s, c360_reader=_dead_reader)
    with pytest.raises(ApiError) as e:
        auth.authenticate("CNTR0235", "any-password", portal="app")
    assert e.value.status == 503 and e.value.code == "data_source_unavailable"


def test_superadmin_portal_never_uses_external(tmp_path):
    auth = _service(tmp_path)
    # CNTR0688 is valid in Customer360 but must NOT be able to enter the Super Admin portal.
    with pytest.raises(ApiError):
        auth.authenticate("CNTR0688", QA_PASSWORD, portal="superadmin")
