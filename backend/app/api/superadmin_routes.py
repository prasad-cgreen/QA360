"""Super Admin portal API (/api/superadmin/*): its own sign-in and session cookie, and the monitoring data.

Separation from the regular app:
  * Sign-in only for accounts with role super_admin (AuthService.authenticate(portal="superadmin")); any other
    account gets the same answer as a wrong password.
  * Session cookie `c360_admin_session` with Path=/api/superadmin: the browser never sends it to the regular API,
    and the regular `c360_session` cookie is never accepted here (current_superadmin reads only the portal cookie).
  * Every endpoint below depends on current_superadmin, so a direct call without a portal session is refused (401).

What the portal does: monitoring (login history, activity log, system status), account management (add QA auditors
by Customer360 employee code, deactivate / reactivate, unlock, QA Admin panel on/off, Super Admin accounts and their
passwords; app.services.accounts), and a
read-only view of every auditor's audits with the .xlsx downloads (the QA Admin panel's data; app.api.admin_routes).
Every change and download is recorded in the activity log.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.deps import (
    Container, check_login_attempt, client_ip, current_superadmin, get_container, record_login_result, user_payload,
)
from app.api import admin_routes
from app.api.routes import LoginBody
from app.core.errors import ApiError
from app.db.appdb import User
from app.services import login_history as login_history_service
from app.services.accounts import AccountsService
from app.services.auth import PURGE_MIN_INTERVAL_S

router = APIRouter(prefix="/api/superadmin", tags=["superadmin"])
COOKIE_PATH = "/api/superadmin"


def _ctx(request: Request, c: Container) -> dict:
    return {"ip": client_ip(request, c.settings), "user_agent": request.headers.get("user-agent")}


# ===================================================================== auth ==
@router.post("/auth/login")
def login(body: LoginBody, request: Request, response: Response, c: Container = Depends(get_container)) -> dict:
    ctx = _ctx(request, c)
    try:
        check_login_attempt(c, "superadmin", body.username, ctx["ip"], ip_limit=5)
        try:
            user = c.auth.authenticate(body.username, body.password, portal="superadmin")
        except ApiError as exc:
            record_login_result(c, "superadmin", body.username, exc)
            raise
    except ApiError as exc:
        if exc.code != "rate_limited":  # the per-IP limit isn't written to the database on every request
            c.audit.record("login_failed", username=body.username.strip().lower(), status=exc.code,
                           detail="Super Admin portal", **ctx)
            c.auth.record_failed_login(body.username, exc.code, ctx["ip"], ctx["user_agent"])
        raise
    record_login_result(c, "superadmin", body.username, None)
    token = c.auth.create_session(user, ctx["ip"], ctx["user_agent"])
    response.set_cookie(
        c.settings.superadmin_cookie_name, token, httponly=True, secure=c.settings.session_cookie_secure,
        samesite="strict", path=COOKIE_PATH, max_age=c.settings.session_absolute_hours * 3600,
    )
    c.audit.record("login", user=user, detail="Super Admin portal", **ctx)
    return {"user": user_payload(user)}


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, c: Container = Depends(get_container)) -> Response:
    token = request.cookies.get(c.settings.superadmin_cookie_name)
    user, ended = c.auth.sign_out(token)
    if user:
        c.audit.record("logout", user=user, status="ok" if ended else "already_ended", detail="Super Admin portal",
                       **_ctx(request, c))
    elif token:
        c.audit.record("logout", status="no_session", detail="Super Admin portal: the session had already ended",
                       **_ctx(request, c))
    response.delete_cookie(c.settings.superadmin_cookie_name, path=COOKIE_PATH)
    response.status_code = 204
    return response


@router.get("/auth/me")
def me(user: User = Depends(current_superadmin)) -> dict:
    return {"user": user_payload(user)}


# =============================================================== monitoring ==
@router.get("/login-history")
def login_history(
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=50, ge=1, le=100),
    username: str | None = Query(default=None, max_length=64),
    start: date | None = Query(default=None, description="India date of sign-in, inclusive"),
    end: date | None = Query(default=None),
    _: User = Depends(current_superadmin),
    c: Container = Depends(get_container),
) -> dict:
    if start and end and start > end:
        raise ApiError(400, "invalid_range", "The start date is after the end date.")
    c.auth.purge_expired(min_interval_s=PURGE_MIN_INTERVAL_S)  # close sessions already past their limit, so none show as active by mistake
    return login_history_service.history(c.appdb, username=username, start=start, end=end,
                                         page=page, page_size=page_size)


# ================================================================= accounts ==
VIA = " (Super Admin portal)"


class UserPatch(BaseModel):
    is_active: bool | None = None
    qa_admin: bool | None = None


class NewSuperAdmin(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class NewAuditor(BaseModel):
    employee_code: str = Field(min_length=1, max_length=64)
    role: str = Field(default="qa_auditor", max_length=32)


class NewPassword(BaseModel):
    password: str = Field(min_length=1, max_length=256)


def _accounts(c: Container) -> AccountsService:
    return AccountsService(c.appdb, c.settings, c.auth)


def _changed(c: Container, actor: User, request: Request, action: str, out: tuple[dict, str]) -> dict:
    user, detail = out
    c.audit.record(action, user=actor, detail=detail + VIA, target=user["username"], **_ctx(request, c))
    return {"user": user}


@router.get("/users")
def users(_: User = Depends(current_superadmin), c: Container = Depends(get_container)) -> dict:
    """Every account in c360_users with its status, sessions, audits and QA Admin access (no password data)."""
    return {"users": _accounts(c).list()}


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserPatch, request: Request, actor: User = Depends(current_superadmin),
                c: Container = Depends(get_container)) -> dict:
    """Deactivate / reactivate an account, or give / take away the QA Admin panel (one change per request)."""
    if (body.is_active is None) == (body.qa_admin is None):
        raise ApiError(400, "validation_error", "Send exactly one of is_active or qa_admin.")
    acc = _accounts(c)
    if body.is_active is not None:
        return _changed(c, actor, request, "user_status", acc.set_active(actor, user_id, body.is_active))
    return _changed(c, actor, request, "user_role", acc.set_qa_admin(actor, user_id, bool(body.qa_admin)))


@router.post("/users/{user_id}/unlock")
def unlock_user(user_id: int, request: Request, actor: User = Depends(current_superadmin),
                c: Container = Depends(get_container)) -> dict:
    return _changed(c, actor, request, "user_unlock", _accounts(c).unlock(user_id))


@router.post("/users/{user_id}/password")
def reset_password(user_id: int, body: NewPassword, request: Request, actor: User = Depends(current_superadmin),
                   c: Container = Depends(get_container)) -> dict:
    """New password for a Super Admin (local) account; its open sessions end. Customer360 accounts: refused."""
    return _changed(c, actor, request, "user_password", _accounts(c).set_password(actor, user_id, body.password))


@router.get("/users/lookup")
def lookup_auditor(code: str = Query(min_length=1, max_length=64), _: User = Depends(current_superadmin),
                   c: Container = Depends(get_container)) -> dict:
    """Who an employee code is in Customer360 (read-only) and whether they can be added to QA360."""
    return _accounts(c).lookup_auditor(code)


@router.post("/users/auditors", status_code=201)
def add_auditor(body: NewAuditor, request: Request, actor: User = Depends(current_superadmin),
                c: Container = Depends(get_container)) -> dict:
    """Add a Customer360 quality analyst to QA360 before their first sign-in, as QA Auditor or QA Admin. They
    sign in with their Customer360 password; nothing is written to Customer360."""
    return _changed(c, actor, request, "user_create",
                    _accounts(c).register_auditor(actor, body.employee_code, body.role))


@router.post("/users", status_code=201)
def create_super_admin(body: NewSuperAdmin, request: Request, actor: User = Depends(current_superadmin),
                       c: Container = Depends(get_container)) -> dict:
    """A new Super Admin account (QA auditors are added by employee code: /users/auditors)."""
    return _changed(c, actor, request, "user_create",
                    _accounts(c).create_super_admin(actor, body.username, body.display_name, body.password))


# =============================================================== QA audits ==
# The QA Admin panel's data, read-only, for the Super Admin (same functions, same limits, same .xlsx).
@router.get("/qa/summary")
async def qa_summary(
    request: Request,
    start: str | None = Query(default=None, max_length=10), end: str | None = Query(default=None, max_length=10),
    user: User = Depends(current_superadmin), c: Container = Depends(get_container),
) -> dict:
    return await admin_routes.summary_for(c, user, request, start, end, via=VIA)


@router.get("/qa/audits")
async def qa_audits(
    request: Request,
    start: str | None = Query(default=None, max_length=10), end: str | None = Query(default=None, max_length=10),
    auditor_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10_000), page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(current_superadmin), c: Container = Depends(get_container),
) -> dict:
    return await admin_routes.audits_for(c, user, request, start, end, auditor_id, page, page_size)


@router.get("/qa/export")
async def qa_export(
    request: Request,
    start: str = Query(min_length=10, max_length=10), end: str = Query(min_length=10, max_length=10),
    auditor_id: int | None = Query(default=None, ge=1),
    user: User = Depends(current_superadmin), c: Container = Depends(get_container),
) -> Response:
    return await admin_routes.export_for(c, user, request, start, end, auditor_id, via=VIA)


@router.get("/audit")
def audit_log(
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=50, ge=1, le=100),
    username: str | None = Query(default=None, max_length=64),
    action: str | None = Query(default=None, max_length=32),
    _: User = Depends(current_superadmin),
    c: Container = Depends(get_container),
) -> dict:
    rows, has_more = c.audit.list(page=page, page_size=page_size, username=username, action=action)
    return {
        "rows": [
            {"id": r.id, "ts": (r.ts if r.ts.tzinfo else r.ts.replace(tzinfo=timezone.utc)).isoformat(),
             "username": r.username, "role": r.role, "action": r.action, "detail": r.detail, "ip": r.ip,
             "status": r.status, "result_count": r.result_count}
            for r in rows
        ],
        "page": page, "page_size": page_size, "has_more": has_more,
    }


@router.get("/status")
async def system_status(_: User = Depends(current_superadmin), c: Container = Depends(get_container)) -> dict:
    st = await run_in_threadpool(c.ds.status)
    fresh = await run_in_threadpool(c.ds.freshness)
    db_ok = st["database"]["reachable"]
    mapping = c.ds.mapping_status
    status = "ok" if db_ok and mapping in ("verified", "mock") else ("degraded" if db_ok else "down")
    return {
        "status": status,
        "data_source": c.ds.name,
        "mapping_status": mapping,
        **st,
        "freshness": {**fresh, "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()},
    }
