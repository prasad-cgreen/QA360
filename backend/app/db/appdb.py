"""The application's OWN small database: users, sessions, access audit log, call-quality audits.

Never the business (read-only) database. Two deployments:
  * SQLite (default, APP_DB_URL): a local file, for tests and offline development.
  * MySQL (APP_DB_MYSQL_DATABASE, e.g. cgreeninternalworkdb): the writable work database on the
    same server as the business DB, reached through its own SSH tunnel. Tables are prefixed
    `c360_` so they never collide with other tables in that shared database.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint,
    create_engine, event, inspect, text,
)
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.db.tunnel import SSHTunnel

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "c360_users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(32))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # when this user's most recent session ended (Sign out, timeout, revocation); detail in c360_login_history
    last_logout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionRow(Base):
    __tablename__ = "c360_sessions"
    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("c360_users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)


class AuditLog(Base):
    __tablename__ = "c360_audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="ok")  # e.g. "invalid_credentials"
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)  # masked, human-readable
    query_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)  # keyed hash of search value
    target: Mapped[str | None] = mapped_column(Text, nullable=True)  # record identifiers accessed
    result_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (Index("ix_c360_audit_user_action_ts", "user_id", "action", "ts"),)


IST = timezone(timedelta(hours=5, minutes=30))


def to_ist(dt: datetime | None) -> datetime | None:
    """UTC (aware or naive-as-UTC) -> naive India wall-clock time, for the *_ist columns."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).replace(tzinfo=None)


# Why a session ended (c360_login_history.logout_reason)
LOGOUT_SIGNED_OUT = "signed_out"  # the user clicked Sign out
LOGOUT_IDLE = "idle_timeout"  # no activity for SESSION_IDLE_MINUTES
LOGOUT_EXPIRED = "session_expired"  # SESSION_ABSOLUTE_HOURS after sign-in
LOGOUT_REVOKED = "revoked"  # password changed / user disabled by an admin
LOGOUT_USER_DELETED = "user_deleted"
LOGOUT_NOT_TRACKED = "not_tracked"  # sign-in imported from c360_audit_log (before 2026-12-05): end unknown


class LoginHistory(Base):
    """One row per sign-in attempt; a successful one is closed when its session ends.

    Times: *_at are UTC (like every other c360_ table); *_at_ist are the same instants in India time,
    so the table can be checked in a SQL client without converting.
    """
    __tablename__ = "c360_login_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    username: Mapped[str] = mapped_column(String(64))
    role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result: Mapped[str] = mapped_column(String(32))  # "ok", or why it failed: invalid_credentials, account_locked
    session_digest: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)  # = c360_sessions.token_digest
    login_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    login_at_ist: Mapped[datetime] = mapped_column(DateTime)
    logout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    logout_at_ist: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    logout_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    audit_log_id: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)  # set on imported rows

    __table_args__ = (Index("ix_c360_login_history_user_login", "username", "login_at"),)


# ------------------------------------------------------- call-quality audits --
# One row per audited call recording, per auditor. Every table carries auditor_id and every query filters
# on it (see app.services.qa.QAStore): an auditor can only ever read, change or export their own audits.
class QAAudit(Base):
    __tablename__ = "c360_qa_audits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    auditor_id: Mapped[int] = mapped_column(Integer)
    auditor_username: Mapped[str] = mapped_column(String(64))
    auditor_name: Mapped[str] = mapped_column(String(128))
    submission_id: Mapped[str] = mapped_column(String(64))  # client-generated; makes a double submit idempotent
    form_version: Mapped[str] = mapped_column(String(32))
    # The audited call (copied from the production database at submit time; never written back there)
    account_id: Mapped[str] = mapped_column(String(64))
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dossier_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cdr_id: Mapped[int] = mapped_column(BigInteger)  # cdr_outcomes.id (newest row of the recording)
    cdr_ids: Mapped[str | None] = mapped_column(String(255), nullable=True)  # all duplicate rows, comma-separated
    recording_url: Mapped[str] = mapped_column(String(2048))
    recording_hash: Mapped[str] = mapped_column(String(64))  # sha256(recording_url): one audit per recording
    call_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    call_time: Mapped[str | None] = mapped_column(String(16), nullable=True)
    employee_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_source: Mapped[str] = mapped_column(String(32))  # apr_records | cdr_outcomes
    process_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    agent_disposition: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # dossier amounts at audit time: POS = portfolio_outstanding, TOS = loan_amount (NULL on audits saved before
    # 2026-12-03; the export then looks them up in the dossier)
    pos_amount: Mapped[Decimal | None] = mapped_column(Numeric(15, 2), nullable=True)
    tos_amount: Mapped[Decimal | None] = mapped_column(Numeric(15, 2), nullable=True)
    # Entered by the auditor
    tl_name: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text)
    actual_disposition: Mapped[str | None] = mapped_column(String(255), nullable=True)
    committed_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    intent_score: Mapped[int | None] = mapped_column(Integer, nullable=True)  # legacy 1-10 (before 2026-12-03)
    capability_score: Mapped[int | None] = mapped_column(Integer, nullable=True)  # legacy 1-10
    intent_band: Mapped[str | None] = mapped_column(String(16), nullable=True)  # e.g. "7.0–8.9"
    capability_band: Mapped[str | None] = mapped_column(String(16), nullable=True)
    fatal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")  # Fatal call: every question scores 0
    # Result
    max_marks: Mapped[int] = mapped_column(Integer)
    obtained_marks: Mapped[int] = mapped_column(Integer)
    percentage: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    grade: Mapped[str] = mapped_column(String(4))
    audit_date: Mapped[date] = mapped_column(Date)  # India date the audit was submitted
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("auditor_id", "recording_hash", name="ux_c360_qa_audits_recording"),
        Index("ix_c360_qa_audits_auditor_date", "auditor_id", "audit_date"),
    )


class QAAuditSection(Base):
    __tablename__ = "c360_qa_audit_sections"
    audit_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    section_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    auditor_id: Mapped[int] = mapped_column(Integer, index=True)
    position: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(128))
    max_marks: Mapped[int] = mapped_column(Integer)
    obtained_marks: Mapped[int] = mapped_column(Integer)
    percentage: Mapped[Decimal] = mapped_column(Numeric(5, 2))


class QAAuditAnswer(Base):
    __tablename__ = "c360_qa_audit_answers"
    audit_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    question_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    auditor_id: Mapped[int] = mapped_column(Integer, index=True)
    section_key: Mapped[str] = mapped_column(String(32))
    position: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(String(255))
    answer: Mapped[str] = mapped_column(String(2))  # Y | N | NA
    assigned_marks: Mapped[int] = mapped_column(Integer)
    obtained_marks: Mapped[int] = mapped_column(Integer)


class AppDB:
    def __init__(self, url: str | URL, tunnel: "SSHTunnel | None" = None) -> None:
        self.tunnel = tunnel
        is_sqlite = str(url).startswith("sqlite")
        # Remote (over the SSH bastion, ~0.45 s per round trip): callers cache and batch, see
        # AuthService and AuditService. SQLite is local and synchronous.
        self.remote = not is_sqlite
        if is_sqlite and str(url).startswith("sqlite:///"):
            Path(str(url).removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        kwargs: dict = {"pool_pre_ping": True}
        if is_sqlite:
            kwargs["connect_args"] = {"check_same_thread": False}
        else:
            kwargs.update(pool_size=3, max_overflow=3, pool_recycle=1800,
                          connect_args={"connect_timeout": 10, "read_timeout": 30, "write_timeout": 30})
        self.engine: Engine = create_engine(url, **kwargs)
        if is_sqlite:
            event.listen(self.engine, "connect", _sqlite_pragmas)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        if self.engine.dialect.name == "mysql":
            # The work-DB account has CREATE but not INDEX/REFERENCES, so SQLAlchemy's separate
            # CREATE INDEX statements and FOREIGN KEY clauses are refused: declare keys inline instead.
            with self.engine.begin() as conn:
                for ddl in MYSQL_DDL:
                    conn.execute(text(ddl))
        else:
            Base.metadata.create_all(self.engine)
        self._add_missing_columns()
        self._create_views()

    def _create_views(self) -> None:
        """Create the c360_login_daily view if it is missing (never replaced: the work-DB account may lack DROP)."""
        try:
            if LOGIN_DAILY_VIEW in inspect(self.engine).get_view_names():
                return
            with self.engine.begin() as conn:
                conn.execute(text(LOGIN_DAILY_VIEW_SQL))
            log.info("App DB: created view %s", LOGIN_DAILY_VIEW)
        except Exception:  # a convenience for SQL clients only; the app never reads the view
            log.warning("App DB: could not create view %s", LOGIN_DAILY_VIEW, exc_info=True)

    def _add_missing_columns(self) -> None:
        """CREATE TABLE IF NOT EXISTS leaves existing tables as they are: add columns introduced later.

        Each is nullable or has a DEFAULT, so existing rows stay valid. Added with a plain
        ALTER TABLE ... ADD COLUMN (the work-DB account has ALTER).
        """
        insp = inspect(self.engine)
        existing = {t: {c["name"] for c in insp.get_columns(t)}
                    for t in {t for t, _, _ in ADDED_COLUMNS} if insp.has_table(t)}
        todo = [(t, c, ddl) for t, c, ddl in ADDED_COLUMNS if t in existing and c not in existing[t]]
        if not todo:
            return
        with self.engine.begin() as conn:
            for table, column, ddl in todo:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                log.info("App DB: added column %s.%s", table, column)

    def session(self) -> Session:
        return self.Session()

    def warm(self, n: int = 3) -> None:
        """Open pooled connections up front (each costs several bastion round trips). Remote only."""
        if not self.remote:
            return
        import threading
        from concurrent.futures import ThreadPoolExecutor

        def _open(_: int):  # noqa: ANN202
            try:
                return self.engine.connect()
            except Exception:
                return None

        def _run() -> None:
            with ThreadPoolExecutor(max_workers=n) as ex:
                conns = list(ex.map(_open, range(n)))
            for c in conns:
                if c is not None:
                    c.close()
            log.info("App DB pool warmed (%d connections)", sum(c is not None for c in conns))

        threading.Thread(target=_run, name="appdb-warmup", daemon=True).start()

    def dispose(self) -> None:
        self.engine.dispose()
        if self.tunnel:
            self.tunnel.stop()


def open_app_db(settings: "Settings") -> AppDB:
    """The app DB from settings: MySQL work database over SSH when configured, else APP_DB_URL."""
    if not settings.app_db_mysql_database:
        return AppDB(settings.app_db_url)
    from app.db.tunnel import SSHTunnel, TunnelConfig

    s = settings
    db_host = s.app_db_mysql_host or s.db_host
    db_port = s.app_db_mysql_port or s.db_port
    db_user = s.app_db_mysql_user or s.db_user
    db_password = s.app_db_mysql_password or s.db_password
    host, port, tunnel = db_host, db_port, None
    if s.ssh_enabled:
        tunnel = SSHTunnel(TunnelConfig(
            ssh_host=s.ssh_host, ssh_port=s.ssh_port, ssh_user=s.ssh_user,
            remote_host=db_host, remote_port=db_port,
            known_hosts_path=s.ssh_known_hosts_path,  # type: ignore[arg-type]
            private_key_path=s.ssh_private_key_path,
            private_key_passphrase=s.ssh_private_key_passphrase.get_secret_value() if s.ssh_private_key_passphrase else None,
            password=s.ssh_password.get_secret_value() if s.ssh_password else None,
            keepalive_s=s.ssh_keepalive_s, connect_timeout_s=s.ssh_connect_timeout_s,
        ))
        tunnel.start()
        host, port = "127.0.0.1", tunnel.local_port  # type: ignore[assignment]
    url = URL.create(
        "mysql+pymysql", username=db_user,
        password=db_password.get_secret_value() if db_password else None,
        host=host, port=port, database=s.app_db_mysql_database, query={"charset": "utf8mb4"},
    )
    log.info("App DB: MySQL database %s on %s (via %s)", s.app_db_mysql_database, db_host,
             "SSH tunnel" if tunnel else "direct")
    return AppDB(url, tunnel)


# MySQL tables, equivalent to the models above (sessions.user_id has no FOREIGN KEY: the account lacks
# REFERENCES; AuthService already treats a session whose user is gone as invalid). DATETIME values are UTC.
MYSQL_DDL = (
    """CREATE TABLE IF NOT EXISTS c360_users (
        id INT NOT NULL AUTO_INCREMENT,
        username VARCHAR(64) NOT NULL,
        display_name VARCHAR(128) NOT NULL,
        role VARCHAR(32) NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        is_active TINYINT(1) NOT NULL DEFAULT 1,
        failed_logins INT NOT NULL DEFAULT 0,
        locked_until DATETIME NULL,
        created_at DATETIME NOT NULL,
        last_login_at DATETIME NULL,
        last_logout_at DATETIME NULL,
        PRIMARY KEY (id),
        UNIQUE KEY ix_c360_users_username (username)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: local user accounts'""",
    """CREATE TABLE IF NOT EXISTS c360_sessions (
        token_digest VARCHAR(64) NOT NULL,
        user_id INT NOT NULL,
        created_at DATETIME NOT NULL,
        last_seen_at DATETIME NOT NULL,
        ip VARCHAR(64) NULL,
        user_agent VARCHAR(256) NULL,
        PRIMARY KEY (token_digest),
        KEY ix_c360_sessions_user_id (user_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: sign-in sessions (token digests only)'""",
    """CREATE TABLE IF NOT EXISTS c360_audit_log (
        id INT NOT NULL AUTO_INCREMENT,
        ts DATETIME NOT NULL,
        user_id INT NULL,
        username VARCHAR(64) NULL,
        role VARCHAR(32) NULL,
        action VARCHAR(32) NOT NULL,
        status VARCHAR(32) NOT NULL,
        detail TEXT NULL,
        query_hash VARCHAR(64) NULL,
        target TEXT NULL,
        result_count INT NULL,
        ip VARCHAR(64) NULL,
        user_agent VARCHAR(256) NULL,
        request_id VARCHAR(64) NULL,
        PRIMARY KEY (id),
        KEY ix_c360_audit_log_ts (ts),
        KEY ix_c360_audit_log_query_hash (query_hash),
        KEY ix_c360_audit_user_action_ts (user_id, action, ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: append-only access audit trail'""",
    """CREATE TABLE IF NOT EXISTS c360_qa_audits (
        id INT NOT NULL AUTO_INCREMENT,
        auditor_id INT NOT NULL,
        auditor_username VARCHAR(64) NOT NULL,
        auditor_name VARCHAR(128) NOT NULL,
        submission_id VARCHAR(64) NOT NULL,
        form_version VARCHAR(32) NOT NULL,
        account_id VARCHAR(64) NOT NULL,
        customer_name VARCHAR(255) NULL,
        dossier_code VARCHAR(64) NULL,
        cdr_id BIGINT NOT NULL,
        cdr_ids VARCHAR(255) NULL,
        recording_url VARCHAR(2048) NOT NULL,
        recording_hash CHAR(64) NOT NULL,
        call_date DATE NULL,
        call_time VARCHAR(16) NULL,
        employee_id VARCHAR(64) NULL,
        agent_name VARCHAR(128) NULL,
        agent_source VARCHAR(32) NOT NULL,
        process_name VARCHAR(255) NULL,
        agent_disposition VARCHAR(255) NULL,
        pos_amount DECIMAL(15,2) NULL,
        tos_amount DECIMAL(15,2) NULL,
        tl_name VARCHAR(64) NOT NULL,
        summary TEXT NOT NULL,
        actual_disposition VARCHAR(255) NULL,
        committed_date DATE NULL,
        intent_score INT NULL,
        capability_score INT NULL,
        intent_band VARCHAR(16) NULL,
        capability_band VARCHAR(16) NULL,
        fatal TINYINT(1) NOT NULL DEFAULT 0,
        max_marks INT NOT NULL,
        obtained_marks INT NOT NULL,
        percentage DECIMAL(5,2) NOT NULL,
        grade VARCHAR(4) NOT NULL,
        audit_date DATE NOT NULL,
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY ux_c360_qa_audits_recording (auditor_id, recording_hash),
        KEY ix_c360_qa_audits_auditor_date (auditor_id, audit_date)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: call-quality audits (one per auditor per recording)'""",
    """CREATE TABLE IF NOT EXISTS c360_qa_audit_sections (
        audit_id INT NOT NULL,
        section_key VARCHAR(32) NOT NULL,
        auditor_id INT NOT NULL,
        position INT NOT NULL,
        title VARCHAR(128) NOT NULL,
        max_marks INT NOT NULL,
        obtained_marks INT NOT NULL,
        percentage DECIMAL(5,2) NOT NULL,
        PRIMARY KEY (audit_id, section_key),
        KEY ix_c360_qa_audit_sections_auditor_id (auditor_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: section-wise scores of each call-quality audit'""",
    """CREATE TABLE IF NOT EXISTS c360_qa_audit_answers (
        audit_id INT NOT NULL,
        question_key VARCHAR(64) NOT NULL,
        auditor_id INT NOT NULL,
        section_key VARCHAR(32) NOT NULL,
        position INT NOT NULL,
        question VARCHAR(255) NOT NULL,
        answer VARCHAR(2) NOT NULL,
        assigned_marks INT NOT NULL,
        obtained_marks INT NOT NULL,
        PRIMARY KEY (audit_id, question_key),
        KEY ix_c360_qa_audit_answers_auditor_id (auditor_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: Y/N/NA answers and marks of each call-quality audit'""",
    """CREATE TABLE IF NOT EXISTS c360_login_history (
        id INT NOT NULL AUTO_INCREMENT,
        user_id INT NULL,
        username VARCHAR(64) NOT NULL,
        role VARCHAR(32) NULL,
        result VARCHAR(32) NOT NULL,
        session_digest VARCHAR(64) NULL,
        login_at DATETIME NOT NULL,
        login_at_ist DATETIME NOT NULL,
        logout_at DATETIME NULL,
        logout_at_ist DATETIME NULL,
        logout_reason VARCHAR(32) NULL,
        duration_s INT NULL,
        ip VARCHAR(64) NULL,
        user_agent VARCHAR(256) NULL,
        audit_log_id INT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY ux_c360_login_history_session (session_digest),
        UNIQUE KEY ux_c360_login_history_audit (audit_log_id),
        KEY ix_c360_login_history_user_login (username, login_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: sign-in / sign-out history (UTC and IST)'""",
)

# Daily sign-in / sign-out counts per user, by India date, straight from c360_login_history (for checking
# in a SQL client; the API computes the same numbers). Logins count on the day they happened, logouts on
# the day the session ended. "logouts" = Sign out clicked; "auto_logouts" = timed out, revoked or deleted.
LOGIN_DAILY_VIEW = "c360_login_daily"
LOGIN_DAILY_VIEW_SQL = f"""CREATE VIEW {LOGIN_DAILY_VIEW} AS
SELECT e.day AS day_ist, e.username AS username, SUM(e.login) AS logins, SUM(e.failed) AS failed_logins,
       SUM(e.signed_out) AS logouts, SUM(e.auto_out) AS auto_logouts
FROM (
    SELECT DATE(login_at_ist) AS day, username,
           CASE WHEN result = 'ok' THEN 1 ELSE 0 END AS login,
           CASE WHEN result = 'ok' THEN 0 ELSE 1 END AS failed,
           0 AS signed_out, 0 AS auto_out
    FROM c360_login_history
    UNION ALL
    SELECT DATE(logout_at_ist) AS day, username, 0 AS login, 0 AS failed,
           CASE WHEN logout_reason = '{LOGOUT_SIGNED_OUT}' THEN 1 ELSE 0 END AS signed_out,
           CASE WHEN logout_reason = '{LOGOUT_SIGNED_OUT}' THEN 0 ELSE 1 END AS auto_out
    FROM c360_login_history
    WHERE logout_at_ist IS NOT NULL
) e
GROUP BY e.day, e.username"""

# Columns added after their table was first created: (table, column, type). Fixed literals, never user input.
ADDED_COLUMNS = (
    ("c360_qa_audits", "pos_amount", "DECIMAL(15,2) NULL"),  # 2026-12-03
    ("c360_qa_audits", "tos_amount", "DECIMAL(15,2) NULL"),  # 2026-12-03
    ("c360_qa_audits", "intent_band", "VARCHAR(16) NULL"),  # 2026-12-03
    ("c360_qa_audits", "capability_band", "VARCHAR(16) NULL"),  # 2026-12-03
    ("c360_qa_audits", "fatal", "TINYINT(1) NOT NULL DEFAULT 0"),  # 2026-12-03
    ("c360_users", "last_logout_at", "DATETIME NULL"),  # 2026-12-05
)

# Table names before the c360_ prefix (older SQLite files).
LEGACY_TABLES = {"users": User, "audit_log": AuditLog}


# Everything migrate_from copies, parents first. Open sessions are copied too, so signed-in users stay signed
# in and their c360_login_history rows still close with the real end time.
MIGRATED_MODELS = (User, SessionRow, AuditLog, LoginHistory, QAAudit, QAAuditSection, QAAuditAnswer)


def migrate_from(source_url: str, target: AppDB) -> dict[str, int]:
    """Copy the app tables from another app DB (e.g. the local SQLite file) into `target`.

    Rows already present in the target (same primary key) are skipped, so it can be re-run safely.
    Legacy unprefixed tables (users, audit_log) of older SQLite files are read too.
    """
    src = create_engine(source_url)
    names = set(inspect(src).get_table_names())
    # Unprefixed legacy names only ever existed in local SQLite files. A MySQL work database can hold unrelated
    # business tables with the same names (e.g. `users`), which must never be read as app data.
    legacy_of = ({m.__tablename__: t for t, m in LEGACY_TABLES.items()}
                 if src.dialect.name == "sqlite" else {})
    copied: dict[str, int] = {}
    target.create_all()
    with src.connect() as sc, target.session() as ses:
        for model in MIGRATED_MODELS:
            # Read both spellings: a file can hold the old tables plus newer prefixed ones. The prefixed table
            # goes first and keeps its ids (c360_login_history.audit_log_id points at them). Legacy ids can
            # collide with different prefixed rows: legacy users are matched by username, legacy audit
            # entries by content and appended with new ids.
            prefixed, legacy = model.__tablename__, legacy_of.get(model.__tablename__)
            tables = [t for t in (prefixed, legacy) if t and t in names]
            if not tables:
                continue
            pk = [c.name for c in model.__table__.primary_key.columns]
            have = {tuple(r) for r in ses.execute(text(f"SELECT {', '.join(pk)} FROM {prefixed}"))}
            if model is User:
                seen = {r[0] for r in ses.execute(text("SELECT username FROM c360_users"))}
            elif model is AuditLog:
                seen = {_audit_sig(r) for r in ses.execute(
                    text("SELECT action, username, request_id, ts FROM c360_audit_log")).mappings()}
            else:
                seen = set()
            cols = [c.name for c in model.__table__.columns]
            utc_cols = {c.name for c in model.__table__.columns if isinstance(c.type, DateTime) and c.type.timezone}
            local_cols = {c.name for c in model.__table__.columns if isinstance(c.type, DateTime) and not c.type.timezone}
            date_cols = {c.name for c in model.__table__.columns if isinstance(c.type, Date)}
            n = 0
            for table in tables:
                is_legacy = table == legacy
                for row in sc.execute(text(f"SELECT * FROM {table}")).mappings():
                    key = tuple(_pk_value(row[c]) for c in pk)
                    sig = row["username"] if model is User else _audit_sig(row) if model is AuditLog else None
                    new_id = False
                    if is_legacy:
                        if sig in seen:
                            continue
                        if model is AuditLog:
                            new_id = True  # never reuse a legacy id: it may belong to another entry
                        elif key in have:
                            continue
                    elif key in have:
                        continue
                    have.add(key)
                    if sig is not None:
                        seen.add(sig)
                    vals = {}
                    for c in cols:
                        if c not in row:
                            continue
                        v = row[c]
                        if c in utc_cols:
                            v = _aware(v)
                        elif c in local_cols:
                            v = _naive(v)
                        elif c in date_cols and isinstance(v, str) and v:
                            v = date.fromisoformat(v[:10])
                        vals[c] = v
                    if new_id:
                        vals.pop("id", None)
                    ses.add(model(**vals))
                    n += 1
                ses.commit()  # prefixed rows (explicit ids) are written before legacy ones get new ids
            copied[model.__tablename__] = n
    src.dispose()
    return copied


def _audit_sig(row) -> tuple:  # noqa: ANN001
    """Identity of an audit entry independent of its id: request id when present, else time to the minute."""
    ts = _aware(row["ts"])
    minute = ts.strftime("%Y-%m-%d %H:%M") if isinstance(ts, datetime) else str(ts)[:16]
    return (row["action"], row["username"] or "", row["request_id"] or minute)


def _pk_value(v):  # noqa: ANN001, ANN202
    return int(v) if isinstance(v, bool) else v


def _naive(v):  # noqa: ANN001, ANN202
    """A local (IST) wall-clock value: parse ISO strings, keep it naive."""
    if isinstance(v, str) and len(v) >= 19 and v[4] == "-" and v[10] in " T":
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return v
    return v.replace(tzinfo=None) if isinstance(v, datetime) else v


def _aware(v):  # noqa: ANN001, ANN202
    """SQLite returns naive datetimes (or ISO strings); store them as UTC."""
    if isinstance(v, str) and len(v) >= 19 and v[4] == "-" and v[10] in " T":
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return v
    if isinstance(v, datetime) and v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v


def _sqlite_pragmas(dbapi_conn, _rec) -> None:  # noqa: ANN001
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()
