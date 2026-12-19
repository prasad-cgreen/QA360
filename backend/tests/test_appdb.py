"""App DB: c360_ tables, migration from older files, and the remote-mode (cached / batched) services."""
from __future__ import annotations

from sqlalchemy import create_engine, inspect, select, text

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
    with db.engine.begin() as c:  # make it look like the table from before 2026-12-03 (and its unique key)
        c.execute(text("DROP TABLE c360_qa_audits"))
        c.execute(text(_OLD_AUDITS_TABLE))
        c.execute(text("INSERT INTO c360_qa_audits (auditor_id, auditor_username, auditor_name, submission_id, "
                       "form_version, account_id, cdr_id, recording_url, recording_hash, agent_source, tl_name, "
                       "summary, max_marks, obtained_marks, percentage, grade, audit_date, created_at, updated_at) "
                       "VALUES (1, 'a', 'A', 's', 'v', 'ACC', 1, 'https://x/y.mp3', 'h', 'cdr_outcomes', 'T', 'ok', "
                       "100, 98, 98, 'A+', '2026-12-03', '2026-12-03 10:00:00', '2026-12-03 10:00:00')"))
        # a second audit that was already updated before the one-update limit existed
        c.execute(text("INSERT INTO c360_qa_audits (auditor_id, auditor_username, auditor_name, submission_id, "
                       "form_version, account_id, cdr_id, recording_url, recording_hash, agent_source, tl_name, "
                       "summary, max_marks, obtained_marks, percentage, grade, audit_date, created_at, updated_at) "
                       "VALUES (1, 'a', 'A', 's2', 'v', 'ACC2', 2, 'https://x/z.mp3', 'h2', 'cdr_outcomes', 'T', 'ok', "
                       "100, 98, 98, 'A+', '2026-12-03', '2026-12-03 10:00:00', '2026-12-03 10:05:00')"))
    db.dispose()
    db = AppDB(f"sqlite:///{path}")
    db.create_all()
    db.create_all()  # idempotent
    with db.engine.connect() as c:
        cols = {r[1] for r in c.execute(text("PRAGMA table_info(c360_qa_audits)"))}
        assert {"pos_amount", "tos_amount", "intent_band", "capability_band", "fatal"} <= cols
        assert {"update_count", "status", "original_id", "active_slot"} <= cols
        rows = c.execute(text("SELECT account_id, pos_amount, fatal, update_count, status, active_slot "
                              "FROM c360_qa_audits ORDER BY id")).all()
        # the audit already updated is locked; the untouched one keeps its one update; both are current
        assert [tuple(r) for r in rows] == [("ACC", None, 0, 0, "Active", 1), ("ACC2", None, 0, 1, "Active", 1)]
        uniques = {tuple(u["column_names"]) for u in inspect(db.engine).get_unique_constraints("c360_qa_audits")}
        assert uniques == {("auditor_id", "recording_hash", "active_slot"), ("original_id",)}
    with db.engine.begin() as c:  # an Edited copy of the same recording now fits next to the Active one
        c.execute(text("UPDATE c360_qa_audits SET status = 'Edited', active_slot = NULL WHERE account_id = 'ACC'"))
        c.execute(text("INSERT INTO c360_qa_audits (auditor_id, auditor_username, auditor_name, submission_id, "
                       "form_version, account_id, cdr_id, recording_url, recording_hash, agent_source, tl_name, "
                       "summary, max_marks, obtained_marks, percentage, grade, audit_date, created_at, updated_at, "
                       "original_id, update_count) VALUES (1, 'a', 'A', 's', 'v', 'ACC', 1, 'https://x/y.mp3', 'h', "
                       "'cdr_outcomes', 'T2', 'ok', 100, 98, 98, 'A+', '2026-12-03', '2026-12-03 10:00:00', "
                       "'2026-12-19 10:00:00', 1, 1)"))
    db.dispose()


# c360_qa_audits as created before 2026-12-03: no POS/TOS/ranges/fatal, unique per auditor + recording.
_OLD_AUDITS_TABLE = """CREATE TABLE c360_qa_audits (
    id INTEGER PRIMARY KEY, auditor_id INTEGER NOT NULL, auditor_username VARCHAR(64) NOT NULL,
    auditor_name VARCHAR(128) NOT NULL, submission_id VARCHAR(64) NOT NULL, form_version VARCHAR(32) NOT NULL,
    account_id VARCHAR(64) NOT NULL, customer_name VARCHAR(255), dossier_code VARCHAR(64), cdr_id BIGINT NOT NULL,
    cdr_ids VARCHAR(255), recording_url VARCHAR(2048) NOT NULL, recording_hash VARCHAR(64) NOT NULL, call_date DATE,
    call_time VARCHAR(16), employee_id VARCHAR(64), agent_name VARCHAR(128), agent_source VARCHAR(32) NOT NULL,
    process_name VARCHAR(255), agent_disposition VARCHAR(255), tl_name VARCHAR(64) NOT NULL, summary TEXT NOT NULL,
    actual_disposition VARCHAR(255), committed_date DATE, intent_score INTEGER, capability_score INTEGER,
    max_marks INTEGER NOT NULL, obtained_marks INTEGER NOT NULL, percentage NUMERIC(5, 2) NOT NULL,
    grade VARCHAR(4) NOT NULL, audit_date DATE NOT NULL, created_at DATETIME, updated_at DATETIME,
    CONSTRAINT ux_c360_qa_audits_recording UNIQUE (auditor_id, recording_hash))"""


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


# ------------------------------------------------------------------ India time --
def test_times_are_stored_as_india_time(tmp_path):
    from datetime import datetime, timedelta, timezone

    from app.db.appdb import IST, SessionRow
    db = AppDB(f"sqlite:///{(tmp_path / 'ist.db').as_posix()}")
    db.create_all()
    moment = datetime(2026, 12, 18, 7, 56, 56, tzinfo=timezone.utc)
    with db.session() as s:
        s.add(User(id=1, username="u", display_name="U", role="qa_auditor", password_hash="x", created_at=moment))
        s.commit()
        s.add(SessionRow(token_digest="d" * 64, user_id=1, created_at=moment, last_seen_at=moment))
        s.commit()
    with db.engine.connect() as c:  # what a SQL client sees in the table: India wall-clock time
        assert str(c.execute(text("SELECT created_at FROM c360_sessions")).scalar()).startswith("2026-12-18 13:26:56")
    with db.session() as s:  # what the app reads: the same moment, as an aware India time
        got = s.scalar(select(SessionRow.created_at))
        assert got == moment and got.utcoffset() == timedelta(hours=5, minutes=30) and got.tzinfo == IST
        # comparisons in SQL use India time too
        assert s.scalar(select(SessionRow).where(SessionRow.created_at <= moment + timedelta(seconds=1))) is not None
        assert s.scalar(select(SessionRow).where(SessionRow.created_at < moment)) is None


def test_old_utc_times_are_converted_once(tmp_path):
    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    db = AppDB(url)
    db.create_all()
    with db.engine.begin() as c:  # a database from before the change: UTC values, no marker
        c.execute(text("DELETE FROM c360_meta"))
        c.execute(text("INSERT INTO c360_users (id, username, display_name, role, password_hash, is_active, "
                       "failed_logins, created_at, last_login_at) VALUES "
                       "(1, 'u', 'U', 'qa_auditor', 'x', 1, 0, '2026-12-18 07:56:56.000000', NULL)"))
        c.execute(text("INSERT INTO c360_login_history (username, result, login_at, login_at_ist) VALUES "
                       "('u', 'ok', '2026-12-18 07:56:56.000000', '2026-12-18 13:26:56.000000')"))
    for _ in range(2):  # every startup runs create_all: the shift happens only the first time
        AppDB(url).create_all()
        with db.engine.connect() as c:
            assert str(c.execute(text("SELECT created_at FROM c360_users")).scalar()).startswith("2026-12-18 13:26:56")
            row = c.execute(text("SELECT login_at, login_at_ist, last_login_at FROM c360_login_history "
                                 "LEFT JOIN c360_users ON 1=1")).one()
            assert str(row[0]).startswith("2026-12-18 13:26:56")  # shifted
            assert str(row[1]).startswith("2026-12-18 13:26:56")  # already India time: untouched
            assert row[2] is None
            assert c.execute(text("SELECT v FROM c360_meta WHERE k = 'time_zone'")).scalar() == "IST"
