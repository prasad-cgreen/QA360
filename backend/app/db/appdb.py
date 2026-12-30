"""The application's OWN small database: users, sessions, access audit log, call-quality audits.

Never the business (read-only) database. Two deployments:
  * SQLite (default, APP_DB_URL): a local file, for tests and offline development.
  * MySQL (APP_DB_MYSQL_DATABASE, e.g. cgreeninternalworkdb): the writable work database on the
    same server as the business DB, reached through its own SSH tunnel. Tables are prefixed
    `c360_` so they never collide with other tables in that shared database.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint,
    create_engine, event, exc, inspect, text,
)
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.types import TypeDecorator

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.db.tunnel import SSHTunnel

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving: always UTC + 5:30


class ISTDateTime(TypeDecorator):
    """A moment in time, stored in the table as India wall-clock time (plain DATETIME, e.g. 2026-12-18 13:26:56).

    So the c360_ tables read in India time in any SQL client. In Python the value is always timezone-aware:
    anything written is converted to India time (a naive value is taken as UTC, as everywhere in this app), and
    anything read comes back as an aware India time, so comparisons with utcnow() stay exact.
    """
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):  # noqa: ANN001, ANN201
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(IST).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):  # noqa: ANN001, ANN201
        if isinstance(value, datetime):
            return value.replace(tzinfo=IST) if value.tzinfo is None else value.astimezone(IST)
        return value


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
    locked_until: Mapped[datetime | None] = mapped_column(ISTDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(ISTDateTime(), nullable=True)
    # when this user's most recent session ended (Sign out, timeout, revocation); detail in c360_login_history
    last_logout_at: Mapped[datetime | None] = mapped_column(ISTDateTime(), nullable=True)


class SessionRow(Base):
    __tablename__ = "c360_sessions"
    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("c360_users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)


class AuditLog(Base):
    __tablename__ = "c360_audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow, index=True)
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

    Times: like every c360_ table, *_at are India time (ISTDateTime; UTC before 2026-12-19). The *_ist columns
    are older copies of the same instants in India time, kept for SQL that already uses them.
    """
    __tablename__ = "c360_login_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    username: Mapped[str] = mapped_column(String(64))
    role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result: Mapped[str] = mapped_column(String(32))  # "ok", or why it failed: invalid_credentials, account_locked
    session_digest: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)  # = c360_sessions.token_digest
    login_at: Mapped[datetime] = mapped_column(ISTDateTime())
    login_at_ist: Mapped[datetime] = mapped_column(DateTime)
    logout_at: Mapped[datetime | None] = mapped_column(ISTDateTime(), nullable=True)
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
AUDIT_ACTIVE = "Active"  # the current version of an audit (the one every screen shows)
AUDIT_EDITED = "Edited"  # a submitted version that was later updated (kept for history)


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
    # One update per audit. Updating does not overwrite: the submitted row becomes status "Edited" (kept as
    # history, with its own sections/answers) and a NEW row holds the updated audit: status "Active",
    # original_id = the submitted row's id, update_count = 1 (locked). Every screen and export reads Active rows.
    update_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default=AUDIT_ACTIVE, server_default=AUDIT_ACTIVE)
    original_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 1 while Active, NULL once Edited: the unique key (auditor_id, recording_hash, active_slot) then allows
    # one Active audit per auditor per recording and any number of Edited ones (NULLs never collide).
    active_slot: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)

    __table_args__ = (
        UniqueConstraint("auditor_id", "recording_hash", "active_slot", name="ux_c360_qa_audits_active"),
        UniqueConstraint("original_id", name="ux_c360_qa_audits_original"),  # an original is updated once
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


class QATLName(Base):
    """A TL name auditors can pick on the audit form. One list shared by all auditors, editable by them.

    Removing a name only hides it (is_active = 0): audits that already name that TL keep it, and adding the same
    name again brings the row back. name_key = the name lower-cased with single spaces (no duplicates by case).
    """
    __tablename__ = "c360_qa_tl_names"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    name_key: Mapped[str] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # username; NULL = the starting list
    created_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)
    removed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(ISTDateTime(), nullable=True)


class QAAdminGrant(Base):
    """QA Admin panel access given from the Super Admin portal (on top of QA_ADMIN_EMPLOYEE_CODES in the settings).
    One row per account (the c360_users username); taking it away deletes the row."""
    __tablename__ = "c360_qa_admin_grants"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    granted_by: Mapped[str] = mapped_column(String(64))
    granted_at: Mapped[datetime] = mapped_column(ISTDateTime(), default=utcnow)


class Meta(Base):
    """Settings of the app database itself, e.g. time_zone = IST once the stored times were converted."""
    __tablename__ = "c360_meta"
    k: Mapped[str] = mapped_column(String(64), primary_key=True)
    v: Mapped[str] = mapped_column(String(255))


REMOTE_POOL_SIZE = 6
# A pooled connection unused for longer than this is pinged before reuse (the tunnel or server may have
# dropped it). One used more recently is handed out without a ping.
IDLE_PING_AFTER_S = 20.0
_SERVER_STATUS_IN_TRANS = 1  # MySQL SERVER_STATUS_IN_TRANS flag


def _install_remote_pool_events(engine: Engine, tunnel: "SSHTunnel | None") -> None:
    """Cheaper replacements for pool_pre_ping and reset-on-return, for the remote (bastion) app DB."""

    def tunnel_gen() -> int:
        return tunnel.status.reconnects if tunnel is not None else 0

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, rec) -> None:  # noqa: ANN001
        rec.info["tunnel_gen"] = tunnel_gen()
        rec.info["last_used"] = time.monotonic()

    @event.listens_for(engine, "checkout")
    def _on_checkout(dbapi_conn, rec, proxy) -> None:  # noqa: ANN001
        # A connection opened before the SSH tunnel reconnected is dead: replace it without a round trip.
        if rec.info.get("tunnel_gen", tunnel_gen()) != tunnel_gen():
            raise exc.DisconnectionError("SSH tunnel reconnected since this connection was opened")
        last = rec.info.get("last_used")
        if last is None or time.monotonic() - last > IDLE_PING_AFTER_S:
            try:
                dbapi_conn.ping(reconnect=False)
            except Exception as e:  # the pool discards it and checks out (or opens) another
                raise exc.DisconnectionError("stale pooled connection") from e

    @event.listens_for(engine, "checkin")
    def _on_checkin(dbapi_conn, rec) -> None:  # noqa: ANN001
        rec.info["last_used"] = time.monotonic()

    @event.listens_for(engine, "reset")
    def _on_reset(dbapi_conn, rec, reset_state) -> None:  # noqa: ANN001
        # Default reset-on-return sends ROLLBACK every time. Skip it when the connection is already clean:
        # SQLAlchemy closed the transaction itself (rolled back in Connection.close()), or the last command
        # was a COMMIT/ROLLBACK and the server reports no open transaction.
        if reset_state.terminate_only or reset_state.transaction_was_reset:
            return
        if getattr(dbapi_conn, "server_status", _SERVER_STATUS_IN_TRANS) & _SERVER_STATUS_IN_TRANS:
            dbapi_conn.rollback()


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
        self.pool_size = REMOTE_POOL_SIZE if self.remote else 0
        if is_sqlite:
            kwargs["connect_args"] = {"check_same_thread": False}
        else:
            # Each round trip crosses the bastion, so the two per-checkout extras are dropped:
            #  * pool_pre_ping (a PING on EVERY checkout) -> ping only a connection that sat idle, see
            #    _install_remote_pool_events;
            #  * the pool's ROLLBACK on return after a COMMIT (the connection is already clean).
            # The pool is big enough that the Super Admin page's parallel requests, the audit writer and the
            # session sweeper never open overflow connections, each of which costs several round trips.
            kwargs.update(pool_pre_ping=False, pool_reset_on_return=None, pool_size=REMOTE_POOL_SIZE,
                          max_overflow=4, pool_recycle=1800,
                          connect_args={"connect_timeout": 10, "read_timeout": 30, "write_timeout": 30})
        self.engine: Engine = create_engine(url, **kwargs)
        if is_sqlite:
            event.listen(self.engine, "connect", _sqlite_pragmas)
        else:
            _install_remote_pool_events(self.engine, tunnel)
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
        self._swap_audit_keys()
        self._convert_times_to_ist()
        self._create_views()

    def _convert_times_to_ist(self) -> None:
        """Once per database: shift the times written before 2026-12-19 (UTC) to India time.

        Up to then the time columns held UTC; since then they hold India time (ISTDateTime). The marker row
        c360_meta.time_zone = 'IST' is inserted in the SAME transaction as the shift: a second process starting
        at the same moment waits on that row and then finds it, so the shift can never run twice. A new, empty
        database just gets the marker.
        """
        cols = [(t.name, c.name) for t in Base.metadata.sorted_tables for c in t.columns
                if isinstance(c.type, ISTDateTime)]
        mysql = self.engine.dialect.name == "mysql"
        try:
            with self.engine.begin() as conn:
                try:
                    conn.execute(text("INSERT INTO c360_meta (k, v) VALUES ('time_zone', 'IST')"))
                except IntegrityError:
                    return  # already done
                n = 0
                for table, col in cols:
                    shifted = f"{col} + INTERVAL 330 MINUTE" if mysql else f"datetime({col}, '+330 minutes')"
                    n += conn.execute(text(f"UPDATE {table} SET {col} = {shifted} WHERE {col} IS NOT NULL")).rowcount
            if n:
                log.info("App DB: converted %d stored time(s) from UTC to India time", n)
        except Exception:
            log.exception("App DB: converting stored times to India time failed (nothing was changed)")
            raise

    def _create_views(self) -> None:
        """Create the views for SQL clients that are missing (never replaced: the work-DB account may lack DROP).

        The *_ist views of 2026-12-19 are dropped: the tables themselves now hold India time.
        """
        views = [(LOGIN_DAILY_VIEW, LOGIN_DAILY_VIEW_SQL)]
        try:
            existing = set(inspect(self.engine).get_view_names())
        except Exception:
            log.warning("App DB: could not list views", exc_info=True)
            return
        for name in OBSOLETE_VIEWS & existing:
            try:
                with self.engine.begin() as conn:
                    conn.execute(text(f"DROP VIEW {name}"))
                log.info("App DB: dropped view %s (the table shows India time itself now)", name)
            except Exception:
                log.warning("App DB: could not drop view %s", name, exc_info=True)
        for name, sql in views:
            if name in existing:
                continue
            try:
                with self.engine.begin() as conn:
                    conn.execute(text(sql))
                log.info("App DB: created view %s", name)
            except Exception:  # a convenience for SQL clients only; the app never reads the views
                log.warning("App DB: could not create view %s", name, exc_info=True)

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
                if fill := BACKFILL.get((table, column)):
                    n = conn.execute(text(fill)).rowcount
                    log.info("App DB: filled %s.%s on %d existing row(s)", table, column, n)

    def _swap_audit_keys(self) -> None:
        """2026-12-19: replace the unique key (auditor_id, recording_hash) by (auditor_id, recording_hash,
        active_slot) + (original_id), so an updated audit can keep its Edited original. Once per database."""
        insp = inspect(self.engine)
        if not insp.has_table("c360_qa_audits"):
            return
        old = [u for u in insp.get_unique_constraints("c360_qa_audits")
               if u["column_names"] == ["auditor_id", "recording_hash"]]
        if self.engine.dialect.name == "mysql":
            old += [i for i in insp.get_indexes("c360_qa_audits")
                    if i.get("unique") and i["column_names"] == ["auditor_id", "recording_hash"]]
        if not old:
            return
        if self.engine.dialect.name == "mysql":
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE c360_qa_audits DROP INDEX {old[0]['name']}, "
                    "ADD UNIQUE KEY ux_c360_qa_audits_active (auditor_id, recording_hash, active_slot), "
                    "ADD UNIQUE KEY ux_c360_qa_audits_original (original_id)"))
        else:  # SQLite can't drop a table's UNIQUE constraint: rebuild the table (no other table references it)
            table = QAAudit.__table__
            with self.engine.begin() as conn:
                have = {c["name"] for c in insp.get_columns("c360_qa_audits")}
                cols = ", ".join(c.name for c in table.columns if c.name in have)
                conn.execute(text("ALTER TABLE c360_qa_audits RENAME TO c360_qa_audits_rebuild"))
                for ix in table.indexes:
                    conn.execute(text(f"DROP INDEX IF EXISTS {ix.name}"))
                table.create(conn)
                conn.execute(text(f"INSERT INTO c360_qa_audits ({cols}) SELECT {cols} FROM c360_qa_audits_rebuild"))
                conn.execute(text("DROP TABLE c360_qa_audits_rebuild"))
        log.info("App DB: c360_qa_audits now keeps updated audits as new versions (unique keys replaced)")

    def session(self) -> Session:
        return self.Session()

    def warm(self, n: int | None = None) -> None:
        """Open pooled connections up front (each costs several bastion round trips). Remote only."""
        if not self.remote:
            return
        n = n or self.pool_size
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
# REFERENCES; AuthService already treats a session whose user is gone as invalid).
# DATETIME values are India time (IST, UTC+5:30; see ISTDateTime); before 2026-12-19 they were UTC.
MYSQL_DDL = (
    """CREATE TABLE IF NOT EXISTS c360_meta (
        k VARCHAR(64) NOT NULL,
        v VARCHAR(255) NOT NULL,
        PRIMARY KEY (k)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: settings of this database (e.g. time_zone = IST)'""",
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
        update_count INT NOT NULL DEFAULT 0,
        status VARCHAR(16) NOT NULL DEFAULT 'Active',
        original_id INT NULL,
        active_slot TINYINT NULL DEFAULT 1,
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY ux_c360_qa_audits_active (auditor_id, recording_hash, active_slot),
        UNIQUE KEY ux_c360_qa_audits_original (original_id),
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
    """CREATE TABLE IF NOT EXISTS c360_qa_admin_grants (
        username VARCHAR(64) NOT NULL,
        granted_by VARCHAR(64) NOT NULL,
        granted_at DATETIME NOT NULL,
        PRIMARY KEY (username)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: QA Admin panel access given in the Super Admin portal'""",
    """CREATE TABLE IF NOT EXISTS c360_qa_tl_names (
        id INT NOT NULL AUTO_INCREMENT,
        name VARCHAR(64) NOT NULL,
        name_key VARCHAR(64) NOT NULL,
        is_active TINYINT(1) NOT NULL DEFAULT 1,
        added_by VARCHAR(64) NULL,
        created_at DATETIME NOT NULL,
        removed_by VARCHAR(64) NULL,
        removed_at DATETIME NULL,
        PRIMARY KEY (id),
        UNIQUE KEY ux_c360_qa_tl_names_key (name_key)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='QA360 app: TL names on the audit form (shared; auditors add/remove)'""",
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

# Views of 2026-12-19 that showed the tables in India time; the tables hold India time themselves now.
OBSOLETE_VIEWS = {"c360_sessions_ist", "c360_users_ist", "c360_login_history_ist", "c360_qa_audits_ist",
                  "c360_audit_log_ist", "c360_qa_tl_names_ist"}

# Columns added after their table was first created: (table, column, type). Fixed literals, never user input.
ADDED_COLUMNS = (
    ("c360_qa_audits", "pos_amount", "DECIMAL(15,2) NULL"),  # 2026-12-03
    ("c360_qa_audits", "tos_amount", "DECIMAL(15,2) NULL"),  # 2026-12-03
    ("c360_qa_audits", "intent_band", "VARCHAR(16) NULL"),  # 2026-12-03
    ("c360_qa_audits", "capability_band", "VARCHAR(16) NULL"),  # 2026-12-03
    ("c360_qa_audits", "fatal", "TINYINT(1) NOT NULL DEFAULT 0"),  # 2026-12-03
    ("c360_users", "last_logout_at", "DATETIME NULL"),  # 2026-12-05
    ("c360_qa_audits", "update_count", "INT NOT NULL DEFAULT 0"),  # 2026-12-19
    ("c360_qa_audits", "status", "VARCHAR(16) NOT NULL DEFAULT 'Active'"),  # 2026-12-19
    ("c360_qa_audits", "original_id", "INT NULL"),  # 2026-12-19
    ("c360_qa_audits", "active_slot", "TINYINT NULL DEFAULT 1"),  # 2026-12-19
)

# Run once, right after the column is added: fills it in for the rows that already exist. An audit is created
# with updated_at = created_at, so a different updated_at means it was already updated (it is then locked).
BACKFILL = {
    ("c360_qa_audits", "update_count"): "UPDATE c360_qa_audits SET update_count = 1 WHERE updated_at <> created_at",
}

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
        # A source written by this version holds India time (c360_meta.time_zone = IST); an older one holds UTC.
        src_ist = "c360_meta" in names and sc.execute(
            text("SELECT v FROM c360_meta WHERE k = 'time_zone'")).scalar() == "IST"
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
            # moments (read as UTC from the source file, stored as India time) / plain India wall-clock columns
            utc_cols = {c.name for c in model.__table__.columns if isinstance(c.type, ISTDateTime)}
            local_cols = {c.name for c in model.__table__.columns if isinstance(c.type, DateTime)}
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
                            v = _aware(v, IST if src_ist else timezone.utc)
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


def _aware(v, tz: timezone = timezone.utc):  # noqa: ANN001, ANN202
    """SQLite returns naive datetimes (or ISO strings): they are in `tz` (UTC in files older than 2026-12-19)."""
    if isinstance(v, str) and len(v) >= 19 and v[4] == "-" and v[10] in " T":
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return v
    if isinstance(v, datetime) and v.tzinfo is None:
        return v.replace(tzinfo=tz)
    return v


def _sqlite_pragmas(dbapi_conn, _rec) -> None:  # noqa: ANN001
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()
