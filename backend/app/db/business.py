"""Read-only access to the existing business database (MySQL), optionally via the SSH tunnel.

Defense in depth against writes:
  1. A dedicated DB account with SELECT-only grants (operational requirement, see docs/SECURITY.md).
  2. Every pooled connection is put into `transaction_read_only = ON`.
  3. `ReadOnlyDB.select()` only accepts a single SELECT/WITH/SHOW/EXPLAIN statement.
  4. Every query runs with bound parameters; identifiers come only from the validated schema mapping.
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any, Mapping, Sequence

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool

from app.core.config import Settings
from app.core.errors import ApiError, DataSourceUnavailable
from app.db.tunnel import SSHTunnel, TunnelConfig

log = logging.getLogger(__name__)

_ALLOWED_START = re.compile(r"^\s*(SELECT|WITH|SHOW|EXPLAIN|DESCRIBE)\b", re.IGNORECASE)
_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|MERGE|DROP|ALTER|CREATE|TRUNCATE|RENAME|GRANT|REVOKE|LOCK|UNLOCK|CALL|"
    r"HANDLER|LOAD|SET|INTO\s+OUTFILE|INTO\s+DUMPFILE|FOR\s+UPDATE|FOR\s+SHARE)\b",
    re.IGNORECASE,
)


def assert_read_only_sql(sql: str) -> None:
    stripped = sql.strip().rstrip(";")
    # Validated identifiers are backtick-quoted; don't let a column named e.g. `call` trip the keyword scan.
    scan = re.sub(r"`[^`]*`", "``", stripped)
    if ";" in scan or "--" in scan or "/*" in scan or "#" in scan:
        raise RuntimeError("Refusing to execute a statement with comments or multiple statements")
    if not _ALLOWED_START.match(scan) or _FORBIDDEN.search(scan):
        raise RuntimeError("Refusing to execute a non read-only statement")


def quote_ident(name: str) -> str:
    """Quote an identifier that has already been validated against information_schema."""
    if not re.fullmatch(r"[A-Za-z0-9_$]{1,64}", name):
        raise ValueError(f"Illegal identifier: {name!r}")
    return f"`{name}`"


class ReadOnlyDB:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.tunnel: SSHTunnel | None = None
        self.engine: Engine | None = None
        self.server_version: str | None = None
        self.supports_max_execution_time = True

    # ------------------------------------------------------------ lifecycle --
    def start(self) -> None:
        s = self.settings
        host, port = s.db_host, s.db_port
        if s.ssh_enabled:
            self.tunnel = SSHTunnel(
                TunnelConfig(
                    ssh_host=s.ssh_host,
                    ssh_port=s.ssh_port,
                    ssh_user=s.ssh_user,
                    remote_host=s.db_host,
                    remote_port=s.db_port,
                    known_hosts_path=s.ssh_known_hosts_path,  # type: ignore[arg-type]
                    private_key_path=s.ssh_private_key_path,
                    private_key_passphrase=s.ssh_private_key_passphrase.get_secret_value()
                    if s.ssh_private_key_passphrase else None,
                    password=s.ssh_password.get_secret_value() if s.ssh_password else None,
                    keepalive_s=s.ssh_keepalive_s,
                    connect_timeout_s=s.ssh_connect_timeout_s,
                )
            )
            self.tunnel.start()
            host, port = "127.0.0.1", self.tunnel.local_port  # type: ignore[assignment]

        url = URL.create(
            "mysql+pymysql",
            username=s.db_user,
            password=s.db_password.get_secret_value() if s.db_password else None,
            host=host,
            port=port,
            database=s.db_name,
            query={"charset": "utf8mb4"},
        )
        connect_args: dict[str, Any] = {
            "connect_timeout": s.db_connect_timeout_s,
            "read_timeout": s.db_read_timeout_s,
            "write_timeout": s.db_read_timeout_s,
        }
        if s.db_ssl_ca:
            connect_args["ssl"] = {"ca": str(s.db_ssl_ca)}
        self.engine = create_engine(
            url,
            poolclass=QueuePool,
            pool_size=s.db_pool_size,
            max_overflow=s.db_max_overflow,
            pool_timeout=s.db_pool_timeout_s,
            pool_recycle=1800,
            # Each round trip over the bastion costs ~0.4 s, so avoid the extra ones:
            #  - AUTOCOMMIT: every SELECT is its own read-only transaction (fresh snapshot, nothing
            #    left open), which makes the pool's ROLLBACK-on-return unnecessary;
            #  - no pre-ping: a dead connection is detected on use and retried once (see select()).
            isolation_level="AUTOCOMMIT",
            pool_reset_on_return=None,
            pool_pre_ping=False,
            connect_args=connect_args,
            hide_parameters=True,  # never log bound values (PII)
        )
        event.listen(self.engine, "connect", self._on_connect)
        try:
            with self.engine.connect() as conn:
                self.server_version = conn.execute(text("SELECT VERSION()")).scalar_one()
            log.info("Connected to business DB (server version %s)", self.server_version)
            threading.Thread(target=self._warm_pool, name="db-pool-warmup", daemon=True).start()
        except SQLAlchemyError as exc:
            log.warning("Business DB not reachable at startup (%s); will retry on demand", type(exc).__name__)

    def _warm_pool(self) -> None:
        """Open the pool's connections up front: each new connection costs several bastion round trips,
        so the first searches (which run queries in parallel) shouldn't pay that."""
        assert self.engine is not None
        n = self.settings.db_pool_size
        with ThreadPoolExecutor(max_workers=n) as ex:
            conns = list(ex.map(lambda _: _try(self.engine.raw_connection), range(n)))  # type: ignore[union-attr]
        for c in conns:
            if c is not None:
                c.close()
        log.info("DB pool warmed (%d connections)", sum(c is not None for c in conns))

    def _on_connect(self, dbapi_conn, _record) -> None:  # noqa: ANN001
        cur = dbapi_conn.cursor()
        try:
            if self.supports_max_execution_time:
                try:  # one round trip for both settings
                    cur.execute("SET SESSION transaction_read_only = ON, "
                                f"SESSION max_execution_time = {int(self.settings.db_statement_timeout_ms)}")
                    return
                except Exception:
                    # MariaDB has max_statement_time instead; MySQL < 5.7.8 has neither.
                    self.supports_max_execution_time = False
                    log.warning("Server does not support max_execution_time; relying on read_timeout only")
            cur.execute("SET SESSION transaction_read_only = ON")
        finally:
            cur.close()

    def stop(self) -> None:
        if self.engine:
            self.engine.dispose()
        if self.tunnel:
            self.tunnel.stop()

    # ------------------------------------------------------------- queries --
    def select(self, sql: str, params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        assert_read_only_sql(sql)
        if self.engine is None:
            raise DataSourceUnavailable()
        if self.tunnel and not self.tunnel.is_connected():
            raise DataSourceUnavailable()
        dbapi = self.engine.dialect.loaded_dbapi
        t0 = time.perf_counter()
        try:
            try:
                rows = self._run(sql, params)
            except dbapi.OperationalError as exc:
                if _err_code(exc) not in _DISCONNECT_CODES:
                    raise
                log.info("Stale DB connection dropped; retrying once")
                rows = self._run(sql, params)
        except dbapi.OperationalError as exc:
            code = _err_code(exc)
            if code == 3024:  # ER_QUERY_TIMEOUT (max_execution_time exceeded)
                log.warning("Business query timed out after %sms", self.settings.db_statement_timeout_ms)
                raise ApiError(504, "query_timeout", "The database took too long to respond. Narrow the request or retry.")
            log.warning("Business DB operational error (code=%s)", code)
            raise DataSourceUnavailable() from None
        except dbapi.Error as exc:
            log.error("Business DB error (%s code=%s)", type(exc).__name__, _err_code(exc))
            raise ApiError(500, "internal_error", "A database error occurred. It has been logged.") from None
        except SQLAlchemyError as exc:  # pool timeout, connect failure
            log.warning("Business DB connection problem (%s)", type(exc).__name__)
            raise DataSourceUnavailable() from None
        elapsed = (time.perf_counter() - t0) * 1000
        if elapsed > 2000:
            log.warning("Slow business query: %.0fms", elapsed)
        return rows

    def _run(self, sql: str, params: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """Run on a raw pooled DBAPI connection.

        SQLAlchemy's Connection emits a ROLLBACK when released, even under AUTOCOMMIT, which costs a
        full extra round trip (~0.4 s over the bastion). The SQL is still compiled by SQLAlchemy
        with bound parameters; nothing is string-formatted.
        """
        assert self.engine is not None
        compiled = text(sql).compile(dialect=self.engine.dialect)
        named = compiled.construct_params(dict(params or {}))
        bound = [named[k] for k in compiled.positiontup] if compiled.positional else named  # type: ignore[union-attr]
        raw = self.engine.raw_connection()
        try:
            cur = raw.cursor()
            try:
                cur.execute(str(compiled), bound)
                cols = [d[0] for d in cur.description] if cur.description else []
                return [dict(zip(cols, r)) for r in cur.fetchall()]
            finally:
                cur.close()
        except self.engine.dialect.loaded_dbapi.OperationalError as exc:
            if _err_code(exc) in _DISCONNECT_CODES:
                raw.invalidate()  # never hand a broken connection back to the pool
            raise
        finally:
            raw.close()  # back to the pool; reset_on_return=None → no ROLLBACK round trip

    def ping(self) -> tuple[bool, float | None]:
        if self.engine is None or (self.tunnel and not self.tunnel.is_connected()):
            return False, None
        t0 = time.perf_counter()
        try:
            self.select("SELECT 1 AS ok")
            latency = round((time.perf_counter() - t0) * 1000, 1)
            if self.server_version is None:
                self.server_version = self.select("SELECT VERSION() AS v")[0]["v"]
            return True, latency
        except ApiError:
            return False, None


# CR_SERVER_GONE_ERROR, CR_SERVER_LOST, CR_COMMANDS_OUT_OF_SYNC, CR_SERVER_LOST_EXTENDED, ER_CLIENT_INTERACTION_TIMEOUT
_DISCONNECT_CODES = {2006, 2013, 2014, 2055, 4031}


def _try(fn):  # noqa: ANN001, ANN202
    try:
        return fn()
    except Exception:
        return None


def _err_code(exc: BaseException) -> Any:
    args = getattr(exc, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def in_clause(prefix: str, values: Sequence[Any]) -> tuple[str, dict[str, Any]]:
    """Build `(:p0, :p1, …)` with bound params for an IN list."""
    if not values:
        raise ValueError("empty IN list")
    params = {f"{prefix}{i}": v for i, v in enumerate(values)}
    return "(" + ", ".join(f":{k}" for k in params) + ")", params
