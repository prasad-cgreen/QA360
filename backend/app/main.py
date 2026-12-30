"""QA360 API: FastAPI application factory."""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.deps import Container
from app.api.admin_routes import router as admin_router
from app.api.qa_routes import router as qa_router
from app.api.routes import router
from app.api.superadmin_routes import router as superadmin_router
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging, request_id_var
from app.core.ratelimit import SlidingWindowLimiter
from app.core.security import RefSigner
from app.datasource.base import DataSource
from app.db.appdb import LOGOUT_EXPIRED, LOGOUT_IDLE, LOGOUT_SIGNED_OUT, LoginHistory, open_app_db
from app.services.audit import AuditService
from app.services.auth import AuthService
from app.services.calls import CallsService
from app.services.qa360 import QA360Service
from app.services.login_history import import_from_audit_log
from app.services.mapping import load_mapping
from app.services.qa import QAService

log = logging.getLogger("app")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def build_datasource(settings: Settings) -> DataSource:
    if settings.data_source == "mock":
        from app.datasource.mock_source import MockDataSource
        return MockDataSource()
    from app.datasource.mysql_source import MySQLDataSource
    return MySQLDataSource(settings, load_mapping(settings.schema_mapping_path))


_END_ACTION = {LOGOUT_IDLE: "session_timeout", LOGOUT_EXPIRED: "session_timeout"}


def _audit_session_end(audit: AuditService, rows: list[LoginHistory]) -> None:
    """Audit-log entry for each session that ended without a Sign out click (timeout, revocation)."""
    for h in rows:
        if h.logout_reason in (LOGOUT_SIGNED_OUT, None):
            continue
        ist = h.logout_at_ist.strftime("%d %b %Y %I:%M:%S %p IST") if h.logout_at_ist else "?"
        audit.record(_END_ACTION.get(h.logout_reason, "session_ended"), username=h.username,
                     status=h.logout_reason, detail=f"logged out automatically at {ist}", ip=h.ip)


class _SessionSweeper:
    """Background thread: every few minutes, end sessions past the idle/absolute limit and record it."""

    def __init__(self, auth: AuthService, every_s: int) -> None:
        self.auth, self.every_s = auth, max(15, every_s)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="session-sweeper", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self.every_s):
            try:
                n = self.auth.purge_expired()
                if n:
                    log.info("Session sweep: logged out %d inactive session(s)", n)
            except Exception:
                log.warning("Session sweep failed", exc_info=True)


def create_app(settings: Settings | None = None, datasource: DataSource | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        appdb = open_app_db(settings)
        # Tolerate a transient tunnel/DB outage at boot: don't let it crash the whole server (which would
        # give the browser ECONNREFUSED/502). The c360_* tables already exist from earlier runs; any new
        # migration simply re-applies on a later healthy boot. Retry briefly, then start in degraded mode.
        for _attempt in range(8):
            try:
                appdb.create_all()
                break
            except Exception:
                if _attempt == 7:
                    log.warning("App DB not reachable at startup; starting in degraded mode "
                                "(DB-backed endpoints will return 503 until the tunnel recovers)",
                                exc_info=True)
                    break
                log.warning("App DB not reachable at startup (attempt %d/8); retrying in 3s", _attempt + 1)
                await asyncio.sleep(3)
        appdb.warm()
        ds = datasource or build_datasource(settings)
        ds.start()
        signer = RefSigner(settings.app_secret_key.get_secret_value().encode(), settings.ref_ttl_minutes * 60)
        # Read-only SELECT against the business DB (Customer360 users table), used to authenticate auditors
        # when external auth is enabled. Absent for the mock source, so dev/offline falls back to local login.
        c360_reader = getattr(getattr(ds, "db", None), "select", None)
        auth = AuthService(appdb, settings, c360_reader=c360_reader)
        audit = AuditService(appdb)
        try:  # sign-ins recorded only in c360_audit_log (before login history existed, or by an older build)
            n = import_from_audit_log(appdb)
            if n:
                log.info("Login history: imported %d earlier sign-in(s) from c360_audit_log", n)
        except Exception:
            log.warning("Login history: import from c360_audit_log failed", exc_info=True)
        auth.on_session_end = lambda rows: _audit_session_end(audit, rows)
        auth.purge_expired()
        sweeper = _SessionSweeper(auth, settings.session_sweep_seconds)
        sweeper.start()
        calls = CallsService(ds, signer, settings)
        app.state.container = Container(
            settings=settings, appdb=appdb, auth=auth, audit=audit,
            limiter=SlidingWindowLimiter(), signer=signer, ds=ds, c360=QA360Service(ds, signer, settings),
            calls=calls, qa=QAService(appdb, calls, signer),
        )
        if ds.name == "mock":
            log.warning("DATA_SOURCE=mock: serving SYNTHETIC data only")
        if settings.is_production and settings.enable_docs:
            log.warning("ENABLE_DOCS=true in production: API docs are exposed to authenticated network users")
        log.info("QA360 API started (env=%s, data_source=%s)", settings.app_env, ds.name)
        try:
            yield
        finally:
            sweeper.stop()
            audit.stop()  # write any queued audit entries first
            ds.stop()
            appdb.dispose()

    app = FastAPI(
        title="QA360 API",
        version="1.0.0",
        description="Read-only customer & loan information service. See docs/API.md.",
        docs_url="/api/docs" if settings.enable_docs else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.enable_docs else None,
        lifespan=lifespan,
    )
    install_error_handlers(app)

    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=settings.allowed_origins, allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Content-Type", "X-Requested-With", "X-C360-Background"],
        )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:16]
        token = request_id_var.set(rid)
        try:
            if request.method not in SAFE_METHODS and request.headers.get("x-requested-with") != "c360":
                return JSONResponse(
                    {"error": {"code": "csrf_failed", "message": "Request blocked.", "request_id": rid}}, status_code=403
                )
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = rid
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    app.include_router(router)
    app.include_router(qa_router)
    app.include_router(superadmin_router)
    app.include_router(admin_router)
    return app


def app_factory() -> FastAPI:  # for `uvicorn app.main:app_factory --factory`
    return create_app()
