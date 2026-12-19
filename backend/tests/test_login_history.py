"""Login / logout history (c360_login_history): written on every sign-in event, closed when a session ends."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, text, update

from app.db.appdb import (
    LOGOUT_EXPIRED, LOGOUT_IDLE, LOGOUT_NOT_TRACKED, LOGOUT_SIGNED_OUT, LOGOUT_USER_DELETED, AppDB, AuditLog, LoginHistory, QAAudit,
    SessionRow, User, migrate_from, to_ist, utcnow,
)
from app.services.login_history import import_from_audit_log
from tests.conftest import PASSWORD, login, superadmin_login


def _db(client) -> AppDB:  # noqa: ANN001
    return client.app_state.container.appdb


def _enable_idle_timeout(client, minutes: int = 60) -> int:  # noqa: ANN001
    """The idle timeout is off by default (SESSION_IDLE_MINUTES=0); these tests cover it when configured."""
    client.app_state.container.settings.session_idle_minutes = minutes
    return minutes


def _history(client, username: str) -> list[LoginHistory]:  # noqa: ANN001
    with _db(client).session() as s:
        return list(s.scalars(select(LoginHistory).where(LoginHistory.username == username).order_by(LoginHistory.id)))


def test_login_and_sign_out_are_stored_with_ist_times(client):
    login(client, "agent1")
    [h] = _history(client, "agent1")
    assert h.result == "ok" and h.logout_at is None and h.session_digest
    assert h.login_at_ist == to_ist(h.login_at)  # same instant, India wall-clock
    assert client.post("/api/auth/logout").status_code == 204
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_SIGNED_OUT and h.logout_at is not None and h.duration_s is not None
    assert h.logout_at_ist == to_ist(h.logout_at)


def test_failed_logins_are_stored(client):
    r = client.post("/api/auth/login", json={"username": "Agent1", "password": "wrong-password-1"})
    assert r.status_code == 401
    client.post("/api/auth/login", json={"username": "nobody", "password": "wrong-password-1"})
    [h] = _history(client, "agent1")
    assert h.result == "invalid_credentials" and h.session_digest is None and h.user_id is not None
    [h] = _history(client, "nobody")
    assert h.result == "invalid_credentials" and h.user_id is None


def test_idle_session_is_closed_at_the_time_it_expired(client):
    idle = _enable_idle_timeout(client)
    login(client, "agent1")
    db = _db(client)
    seen = utcnow() - timedelta(minutes=idle + 5)
    with db.session() as s:  # signed in 1 h ago, last active idle+5 min ago
        s.execute(update(SessionRow).values(last_seen_at=seen, created_at=seen - timedelta(hours=1)))
        s.execute(update(LoginHistory).values(login_at=seen - timedelta(hours=1)))
        s.commit()
    assert client.get("/api/auth/me").status_code == 401
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_IDLE
    expected = seen + timedelta(minutes=idle)
    assert abs((h.logout_at - expected).total_seconds()) < 1


def test_abandoned_sessions_are_closed_before_listing(client):
    _enable_idle_timeout(client)
    login(client, "agent1")
    with _db(client).session() as s:
        s.execute(update(SessionRow).values(last_seen_at=utcnow() - timedelta(hours=2)))
        s.commit()
    client.cookies.clear()
    superadmin_login(client)
    body = client.get("/api/superadmin/login-history", params={"username": "agent1"}).json()
    [row] = body["rows"]
    assert row["active"] is False and row["logout_reason"] == LOGOUT_IDLE


def test_login_history_endpoint_counts_come_from_the_table(client):
    for _ in range(2):
        login(client, "agent1")
        client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "agent1", "password": "wrong-password-1"})
    login(client, "agent1")  # still signed in
    client.cookies.clear()
    superadmin_login(client)
    today = to_ist(utcnow()).date().isoformat()
    body = client.get("/api/superadmin/login-history", params={"username": "agent1", "start": today, "end": today}).json()
    assert body["source"] == "c360_login_history"
    assert len(body["rows"]) == 4
    [day] = body["daily"]
    assert day == {"day": today, "username": "agent1", "logins": 3, "failed_logins": 1, "logouts": 2,
                   "auto_logouts": 0, "active": 1}
    assert body["totals"]["logins"] == 3
    # The SQL view gives the same numbers in a SQL client.
    with _db(client).engine.connect() as c:
        v = c.execute(text("SELECT logins, failed_logins, logouts, auto_logouts FROM c360_login_daily "
                           "WHERE username = 'agent1'")).one()
    assert tuple(v) == (3, 1, 2, 0)


def test_login_history_needs_view_audit(client):
    login(client, "agent1")
    assert client.get("/api/superadmin/login-history").status_code == 401
    superadmin_login(client)
    assert client.get("/api/superadmin/login-history", params={"start": "2026-12-05", "end": "2026-12-01"}).status_code == 400


def test_deleted_user_sessions_are_closed_and_history_kept(client):
    login(client, "agent1")
    auth = client.app_state.container.auth
    with _db(client).session() as s:
        uid = s.scalar(select(User.id).where(User.username == "agent1"))
    auth.revoke_all_for_user(uid, reason=LOGOUT_USER_DELETED)
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_USER_DELETED
    assert client.get("/api/auth/me").status_code == 401


def test_import_from_audit_log_is_idempotent(client):
    db = _db(client)
    old = utcnow() - timedelta(days=3)
    with db.session() as s:
        s.add_all([
            AuditLog(ts=old, user_id=1, username="agent1", role="agent", action="login", status="ok", ip="1.1.1.1"),
            AuditLog(ts=old, username="agent1", action="login_failed", status="invalid_credentials"),
            AuditLog(ts=old, user_id=1, username="agent1", role="agent", action="search", status="ok"),
        ])
        s.commit()
    login(client, "agent1")  # first live row: only older audit entries are imported
    assert import_from_audit_log(db) == 2
    assert import_from_audit_log(db) == 0
    rows = _history(client, "agent1")
    assert [(r.result, r.logout_reason) for r in rows] == [
        ("ok", None), ("ok", LOGOUT_NOT_TRACKED), ("invalid_credentials", None)]


def test_migrate_copies_login_history_and_qa_tables(client, tmp_path):
    login(client, "agent1")
    client.post("/api/auth/logout")
    src = _db(client)
    with src.session() as s:
        s.add(QAAudit(
            auditor_id=1, auditor_username="admin1", auditor_name="Admin1", submission_id="s1", form_version="v1",
            account_id="A1", cdr_id=1, recording_url="u", recording_hash="h" * 64, agent_source="cdr_outcomes",
            tl_name="TL", summary="ok", max_marks=100, obtained_marks=90, percentage=90, grade="A",
            audit_date=to_ist(utcnow()).date(),
        ))
        s.commit()
    target = AppDB(f"sqlite:///{(tmp_path / 'target.db').as_posix()}")
    url = str(src.engine.url)
    copied = migrate_from(url, target)
    assert copied["c360_login_history"] == 1 and copied["c360_qa_audits"] == 1 and copied["c360_users"] == 6
    assert migrate_from(url, target)["c360_login_history"] == 0  # re-run copies nothing twice
    with target.session() as s:
        h = s.scalar(select(LoginHistory))
    assert h.logout_reason == LOGOUT_SIGNED_OUT and h.login_at_ist == to_ist(h.login_at)


def test_import_links_a_session_that_is_still_open(client):
    db = _db(client)
    now = utcnow() - timedelta(minutes=5)
    with db.session() as s:  # signed in by an older build: session + audit entry, no history row
        uid = s.scalar(select(User.id).where(User.username == "agent1"))
        s.add(SessionRow(token_digest="d" * 64, user_id=uid, created_at=now, last_seen_at=now))
        s.add(AuditLog(ts=now, user_id=uid, username="agent1", role="agent", action="login", status="ok"))
        s.commit()
    assert import_from_audit_log(db) == 1
    [h] = _history(client, "agent1")
    assert h.session_digest == "d" * 64 and h.logout_reason is None  # open, closes when the session ends
    client.app_state.container.auth.revoke_all_for_user(uid)
    [h] = _history(client, "agent1")
    assert h.logout_reason == "revoked" and h.logout_at is not None


def _user(client, name: str) -> User:  # noqa: ANN001
    with _db(client).session() as s:
        return s.scalar(select(User).where(User.username == name))


def test_sign_out_sets_last_logout_at_and_is_audited(client):
    login(client, "agent1")
    assert _user(client, "agent1").last_logout_at is None
    assert client.post("/api/auth/logout").status_code == 204
    [h] = _history(client, "agent1")
    u = _user(client, "agent1")
    assert h.logout_reason == LOGOUT_SIGNED_OUT and u.last_logout_at is not None
    assert u.last_logout_at == h.logout_at
    with _db(client).session() as s:
        [a] = s.scalars(select(AuditLog).where(AuditLog.action == "logout")).all()
    assert a.username == "agent1" and a.status == "ok"


def test_sign_out_after_the_session_ended_is_still_recorded(client):
    _enable_idle_timeout(client)
    login(client, "agent1")
    token = client.cookies.get("c360_session")
    with _db(client).session() as s:  # the session timed out meanwhile
        s.execute(update(SessionRow).values(last_seen_at=utcnow() - timedelta(hours=2),
                                            created_at=utcnow() - timedelta(hours=3)))
        s.execute(update(LoginHistory).values(login_at=utcnow() - timedelta(hours=3)))
        s.commit()
    client.app_state.container.auth.purge_expired()
    client.cookies.set("c360_session", token, path="/api")
    assert client.post("/api/auth/logout").status_code == 204
    with _db(client).session() as s:
        logout = s.scalars(select(AuditLog).where(AuditLog.action == "logout")).all()
        timeout = s.scalars(select(AuditLog).where(AuditLog.action == "session_timeout")).all()
    assert [a.status for a in logout] == ["no_session"]
    assert [(a.username, a.status) for a in timeout] == [("agent1", LOGOUT_IDLE)]
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_IDLE  # the timeout stays the recorded end


def test_sign_out_of_a_session_past_its_8_hours_records_the_expiry(client):
    login(client, "agent1")
    signed_in = utcnow() - timedelta(hours=9)
    with _db(client).session() as s:  # over its limit, but the background sweep hasn't closed it yet
        s.execute(update(SessionRow).values(created_at=signed_in, last_seen_at=signed_in))
        s.execute(update(LoginHistory).values(login_at=signed_in))
        s.commit()
    assert client.post("/api/auth/logout").status_code == 204
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_EXPIRED  # not counted as a Sign out
    with _db(client).session() as s:
        assert s.scalars(select(SessionRow)).all() == []
        [a] = s.scalars(select(AuditLog).where(AuditLog.action == "logout")).all()
    assert a.status == "no_session"


def test_sign_out_uses_the_cached_session_with_the_remote_db(client, monkeypatch):
    monkeypatch.setattr(_db(client), "remote", True)  # sessions are cached in memory for the remote DB
    login(client, "agent1")
    assert client.get("/api/auth/me").status_code == 200  # now cached
    assert client.post("/api/auth/logout").status_code == 204
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_SIGNED_OUT
    with _db(client).session() as s:
        assert s.scalars(select(SessionRow)).all() == []
    assert client.app_state.container.auth._cache == {}
    assert client.get("/api/auth/me").status_code == 401  # the token no longer works


def test_background_requests_do_not_count_as_activity(client):
    _enable_idle_timeout(client)
    login(client, "agent1")
    old = utcnow() - timedelta(minutes=10)
    with _db(client).session() as s:
        s.execute(update(SessionRow).values(last_seen_at=old))
        s.commit()
    assert client.get("/api/system/status", headers={"X-C360-Background": "1"}).status_code == 200
    with _db(client).session() as s:
        seen = s.scalar(select(SessionRow.last_seen_at))
    assert abs((seen - old).total_seconds()) < 1
    assert client.get("/api/system/status").status_code == 200  # a real request does
    with _db(client).session() as s:
        assert s.scalar(select(SessionRow.last_seen_at)) > old


def test_sessions_last_8_hours_with_no_idle_timeout_by_default():
    from app.core.config import Settings
    s = Settings(_env_file=None, app_secret_key="x" * 40)
    assert s.session_idle_minutes == 0 and s.session_absolute_hours == 8


def test_inactivity_does_not_end_a_session(client):
    login(client, "agent1")
    long_ago = utcnow() - timedelta(hours=7)
    with _db(client).session() as s:  # signed in 7 h ago and not active since
        s.execute(update(SessionRow).values(last_seen_at=long_ago, created_at=long_ago))
        s.commit()
    assert client.app_state.container.auth.purge_expired() == 0
    assert client.get("/api/auth/me").status_code == 200
    [h] = _history(client, "agent1")
    assert h.logout_at is None and h.logout_reason is None


def test_session_ends_8_hours_after_sign_in_even_when_active(client):
    login(client, "agent1")
    signed_in = utcnow() - timedelta(hours=8, minutes=1)
    with _db(client).session() as s:  # active a moment ago, but signed in just over 8 h ago
        s.execute(update(SessionRow).values(created_at=signed_in, last_seen_at=utcnow()))
        s.execute(update(LoginHistory).values(login_at=signed_in))
        s.commit()
    assert client.get("/api/auth/me").status_code == 401
    [h] = _history(client, "agent1")
    assert h.logout_reason == LOGOUT_EXPIRED
    expected = signed_in + timedelta(hours=8)
    assert abs((h.logout_at - expected).total_seconds()) < 1


def test_new_sign_in_starts_a_fresh_8_hour_session(client):
    r = client.post("/api/auth/login", json={"username": "agent1", "password": PASSWORD})
    assert "max-age=28800" in r.headers["set-cookie"].lower()  # the cookie also lasts 8 h
    with _db(client).session() as s:  # the first session is now past its 8 h
        s.execute(update(SessionRow).values(created_at=utcnow() - timedelta(hours=9)))
        s.commit()
    assert client.get("/api/auth/me").status_code == 401
    login(client, "agent1")  # signing in again: a new session, timed from now
    assert client.get("/api/auth/me").status_code == 200
    with _db(client).session() as s:
        [row] = s.scalars(select(SessionRow)).all()
    assert (utcnow() - row.created_at).total_seconds() < 60
