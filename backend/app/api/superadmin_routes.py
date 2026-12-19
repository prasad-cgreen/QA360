"""Super Admin portal API (/api/superadmin/*): its own sign-in and session cookie, and the monitoring data.

Separation from the regular app:
  * Sign-in only for accounts with role super_admin (AuthService.authenticate(portal="superadmin")); any other
    account gets the same answer as a wrong password.
  * Session cookie `c360_admin_session` with Path=/api/superadmin: the browser never sends it to the regular API,
    and the regular `c360_session` cookie is never accepted here (current_superadmin reads only the portal cookie).
  * Every endpoint below depends on current_superadmin, so a direct call without a portal session is refused (401).
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select

from app.api.deps import (
    Container, check_login_attempt, client_ip, current_superadmin, get_container, record_login_result, user_payload,
)
from app.api.routes import LoginBody
from app.core.errors import ApiError
from app.db.appdb import User
from app.services import login_history as login_history_service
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


@router.get("/users")
def users(_: User = Depends(current_superadmin), c: Container = Depends(get_container)) -> dict:
    """Every account in c360_users, for the user filter (no password data)."""
    def iso(v: datetime | None) -> str | None:
        return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()

    with c.appdb.session() as ses:
        rows = list(ses.scalars(select(User).order_by(User.id)))
    return {"users": [
        {"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
         "is_active": bool(u.is_active), "last_login_at": iso(u.last_login_at), "last_logout_at": iso(u.last_logout_at)}
        for u in rows
    ]}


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
