"""App DB: c360_ tables, migration from older files, and the remote-mode (cached / batched) services."""
from __future__ import annotations

from sqlalchemy import create_engine, select, text

from app.core.config import Settings
from app.core.security import hash_password
from app.db.appdb import AppDB, AuditLog, User, migrate_from
from app.services.audit import AuditService
from app.services.auth import AuthService


def _settings() -> Settings:
    return Settings(_env_file=None, app_secret_key="x" * 40, data_source="mock")


def test_migrate_from_legacy_table_names(tmp_path):
    old = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    eng = create_engine(old)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, display_name TEXT, role TEXT, "
                       "password_hash TEXT, is_active BOOLEAN, failed_logins INT, locked_until DATETIME, "
                       "created_at DATETIME, last_login_at DATETIME)"))
        c.execute(text("INSERT INTO users VALUES (7, 'supriya', 'Supriya', 'admin', 'scrypt$x', 1, 0, NULL, "
                       "'2026-11-20 10:00:00.000000', NULL)"))
        c.execute(text("CREATE TABLE audit_log (id INTEGER PRIMARY KEY, ts DATETIME, user_id INT, username TEXT, role TEXT, "
                       "action TEXT, status TEXT, detail TEXT, query_hash TEXT, target TEXT, result_count INT, ip TEXT, "
                       "user_agent TEXT, request_id TEXT)"))
        c.execute(text("INSERT INTO audit_log VALUES (1, '2026-11-24 09:00:00', 7, 'supriya', 'admin', 'login', 'ok', "
                       "'2026-11-24 looks like a date but is text', NULL, NULL, NULL, '127.0.0.1', 'ua', 'r1')"))
    eng.dispose()
    target = AppDB(f"sqlite:///{(tmp_path / 'new.db').as_posix()}")
    assert migrate_from(old, target) == {"c360_users": 1, "c360_audit_log": 1}
    assert migrate_from(old, target) == {"c360_users": 0, "c360_audit_log": 0}  # re-runnable
    with target.session() as s:
        u = s.scalar(select(User).where(User.username == "supriya"))
        assert u and u.id == 7 and u.role == "admin" and u.password_hash == "scrypt$x"
        a = s.scalar(select(AuditLog))
        assert a.detail.startswith("2026-11-24 looks like") and a.user_id == 7


def test_remote_mode_audit_is_batched_and_counted(tmp_path):
    db = AppDB(f"sqlite:///{(tmp_path / 'a.db').as_posix()}")
    db.create_all()
    db.remote = True  # exercise the background-writer path
    audit = AuditService(db)
    try:
        u = User(id=1, username="a", display_name="A", role="agent", password_hash="x")
        assert audit.count_recent(1, ("search",)) == 0
        for _ in range(3):
            audit.record("search", user=u, detail="loan X")
        audit.record("view_calls", user=u)
        assert audit.count_recent(1, ("search",)) == 3  # cached base + in-memory top-up
        rows, _ = audit.list(page=1, page_size=10, username=None, action=None)  # list() flushes first
        assert [r.action for r in rows].count("search") == 3 and len(rows) == 4
    finally:
        audit.stop()


def test_remote_mode_session_cache_honours_revoke(tmp_path):
    db = AppDB(f"sqlite:///{(tmp_path / 's.db').as_posix()}")
    db.create_all()
    db.remote = True
    with db.session() as s:
        s.add(User(username="b", display_name="B", role="agent", password_hash=hash_password("Correct-Horse-9-Battery")))
        s.commit()
    auth = AuthService(db, _settings())
    user = auth.authenticate("b", "Correct-Horse-9-Battery")
    token = auth.create_session(user, None, None)
    assert auth.resolve(token).username == "b"
    assert auth.resolve(token).username == "b"  # served from cache
    auth.revoke(token)
    assert auth.resolve(token) is None
    t2 = auth.create_session(user, None, None)
    assert auth.resolve(t2) is not None
    auth.revoke_all_for_user(user.id)
    assert auth.resolve(t2) is None


def test_create_all_adds_columns_introduced_later(tmp_path):
    """An existing c360_qa_audits table (created before POS/TOS) gets the new columns; existing rows are kept."""
    path = (tmp_path / "old.db").as_posix()
    db = AppDB(f"sqlite:///{path}")
    db.create_all()
    with db.engine.begin() as c:  # make it look like the table from before 2026-12-03
        c.execute(text("ALTER TABLE c360_qa_audits DROP COLUMN pos_amount"))
        c.execute(text("ALTER TABLE c360_qa_audits DROP COLUMN tos_amount"))
        for col in ("intent_band", "capability_band", "fatal"):
            c.execute(text(f"ALTER TABLE c360_qa_audits DROP COLUMN {col}"))
        c.execute(text("INSERT INTO c360_qa_audits (auditor_id, auditor_username, auditor_name, submission_id, "
                       "form_version, account_id, cdr_id, recording_url, recording_hash, agent_source, tl_name, "
                       "summary, max_marks, obtained_marks, percentage, grade, audit_date, created_at, updated_at) "
                       "VALUES (1, 'a', 'A', 's', 'v', 'ACC', 1, 'https://x/y.mp3', 'h', 'cdr_outcomes', 'T', 'ok', "
                       "100, 98, 98, 'A+', '2026-12-03', '2026-12-03 10:00:00', '2026-12-03 10:00:00')"))
    db.dispose()
    db = AppDB(f"sqlite:///{path}")
    db.create_all()
    db.create_all()  # idempotent
    with db.engine.connect() as c:
        cols = {r[1] for r in c.execute(text("PRAGMA table_info(c360_qa_audits)"))}
        assert {"pos_amount", "tos_amount", "intent_band", "capability_band", "fatal"} <= cols
        assert c.execute(text("SELECT account_id, pos_amount, fatal FROM c360_qa_audits")).one() == ("ACC", None, 0)
    db.dispose()


def test_migrate_keeps_both_audit_logs_when_legacy_ids_collide(tmp_path):
    """An old file holds audit_log ids 1..n AND c360_audit_log ids 1..m (different entries): keep all of them."""
    old = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    src = AppDB(old)
    src.create_all()
    with src.engine.begin() as c:
        c.execute(text("CREATE TABLE audit_log (id INTEGER PRIMARY KEY, ts DATETIME, user_id INT, username TEXT, role TEXT, "
                       "action TEXT, status TEXT, detail TEXT, query_hash TEXT, target TEXT, result_count INT, ip TEXT, "
                       "user_agent TEXT, request_id TEXT)"))
        c.execute(text("INSERT INTO audit_log VALUES (1, '2026-11-24 09:00:00', 1, 'supriya', 'admin', 'login', 'ok', "
                       "NULL, NULL, NULL, NULL, NULL, NULL, 'old-1')"))
        c.execute(text("INSERT INTO c360_audit_log (id, ts, username, action, status, request_id) "
                       "VALUES (1, '2026-11-30 09:00:00', 'supriya', 'search', 'ok', 'new-1')"))
    src.dispose()
    target = AppDB(f"sqlite:///{(tmp_path / 'new.db').as_posix()}")
    assert migrate_from(old, target)["c360_audit_log"] == 2
    assert migrate_from(old, target)["c360_audit_log"] == 0  # re-run: matched by content, not copied twice
    with target.session() as s:
        rows = {r.request_id: r.id for r in s.scalars(select(AuditLog))}
    assert rows == {"new-1": 1, "old-1": 2}  # the prefixed entry keeps its id
