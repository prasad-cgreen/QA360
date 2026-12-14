from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.deps import (
    Container, check_login_attempt, client_ip, current_user, get_container, record_login_result, require, user_payload,
)
from app.core.errors import ApiError
from app.core.security import keyed_hash
from app.db.appdb import User
from app.services.calls import parse_period
from app.services.masking import mask_phone
from app.services.normalize import classify

router = APIRouter(prefix="/api")


def _ctx(request: Request, c: Container) -> dict:
    return {"ip": client_ip(request, c.settings), "user_agent": request.headers.get("user-agent")}


# ===================================================================== auth ==
class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@router.post("/auth/login", tags=["auth"])
def login(body: LoginBody, request: Request, response: Response, c: Container = Depends(get_container)) -> dict:
    ctx = _ctx(request, c)
    try:
        check_login_attempt(c, "app", body.username, ctx["ip"], ip_limit=10)
        try:
            user = c.auth.authenticate(body.username, body.password, portal="app")
        except ApiError as exc:
            record_login_result(c, "app", body.username, exc)
            raise
    except ApiError as exc:
        # A real credential/lockout failure is recorded; not a DB/tunnel outage (503), and not the per-IP limit
        # (one IP hammering the form must not turn into a database write per request).
        if exc.status < 500 and exc.code != "rate_limited":
            c.audit.record("login_failed", username=body.username.strip().lower(), status=exc.code, **ctx)
            c.auth.record_failed_login(body.username, exc.code, ctx["ip"], ctx["user_agent"])
        raise
    record_login_result(c, "app", body.username, None)
    token = c.auth.create_session(user, ctx["ip"], ctx["user_agent"])
    response.set_cookie(
        c.settings.session_cookie_name, token, httponly=True, secure=c.settings.session_cookie_secure,
        samesite="strict", path="/api", max_age=c.settings.session_absolute_hours * 3600,
    )
    c.audit.record("login", user=user, **ctx)
    return {"user": user_payload(user)}


@router.post("/auth/logout", status_code=204, tags=["auth"])
def logout(request: Request, response: Response, c: Container = Depends(get_container)) -> Response:
    token = request.cookies.get(c.settings.session_cookie_name)
    user = c.auth.resolve(token, touch=False)
    ended = c.auth.revoke(token)  # writes logout_at / logout_reason = signed_out in c360_login_history
    if user:
        c.audit.record("logout", user=user, status="ok" if ended else "already_ended", **_ctx(request, c))
    elif token:  # the session had already timed out or been ended: still record the click
        c.audit.record("logout", status="no_session", detail="Sign out clicked; the session had already ended",
                       **_ctx(request, c))
    response.delete_cookie(c.settings.session_cookie_name, path="/api")
    response.status_code = 204
    return response


@router.get("/auth/me", tags=["auth"])
def me(user: User = Depends(current_user)) -> dict:
    return {"user": user_payload(user)}


# =================================================================== system ==
@router.get("/health/live", tags=["system"])
def live() -> dict:
    return {"status": "ok"}


@router.get("/system/status", tags=["system"])
async def system_status(_: User = Depends(current_user), c: Container = Depends(get_container)) -> dict:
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


# =================================================================== search ==
class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=40)
    type: Literal["auto", "phone", "loan"] = "auto"


def _enforce(c: Container, user: User, kind: Literal["search", "view"], ctx: dict) -> None:
    per_min = c.settings.rate_search_per_minute if kind == "search" else c.settings.rate_view_per_minute
    retry = c.limiter.hit(f"{kind}:{user.id}", per_min, 60)
    if retry:
        c.audit.record("rate_limited", user=user, status="blocked", detail=kind, **ctx)
        raise ApiError(429, "rate_limited", "You're going too fast. Please wait a moment.", retry_after=retry)
    actions = ("search",) if kind == "search" else ("view_overview", "view_section", "view_calls", "view_transcript", "view_apr")
    quota = c.settings.quota_search_per_day if kind == "search" else c.settings.quota_views_per_day
    if c.audit.count_recent(user.id, actions) >= quota:
        c.audit.record("quota_exceeded", user=user, status="blocked", detail=kind, **ctx)
        raise ApiError(429, "quota_exceeded",
                       "Daily access limit reached. Contact your supervisor if you need more.", retry_after=3600)


@router.post("/search", tags=["search"])
async def search(body: SearchBody, request: Request, user: User = Depends(require("search")),
                 c: Container = Depends(get_container)) -> dict:
    ctx = _ctx(request, c)
    _enforce(c, user, "search", ctx)
    nq = classify(body.query, body.type, cc=c.settings.phone_country_code, length=c.settings.phone_national_length,
                  loan_pattern=c.settings.loan_number_pattern)
    masked = mask_phone(nq.canonical) if nq.type == "phone" else nq.canonical
    result = await run_in_threadpool(c.c360.search, user, nq)
    # No loan record, but the account number appears in the dialer data: Call Details can still open.
    account_only = None
    if nq.type == "loan" and not result["results"]:
        account_only = await run_in_threadpool(c.calls.account_only, user, nq)
    loans = [l["loan_account_number"] for r in result["results"] for l in r["loans"]]
    if account_only:
        loans.append(account_only["account_number"])
    c.audit.record(
        "search", user=user,
        detail=f"{nq.type} {masked} → {len(result['results'])} customer(s)"
               + ("; calls only (no loan record)" if account_only else ""),
        query_hash=keyed_hash(c.settings.app_secret_key.get_secret_value().encode(), nq.canonical),
        target=",".join(str(x) for x in loans)[:2000] or None, result_count=len(result["results"]), **ctx,
    )
    return {"query_type": nq.type, "normalized": masked, "data_source": c.ds.name, **result,
            "account_only": account_only}


# ================================================================ customers ==
@router.get("/customers/{ref}/overview", tags=["customer"])
async def overview(ref: str, request: Request, user: User = Depends(require("view_customer")),
                   c: Container = Depends(get_container)) -> dict:
    ctx = _ctx(request, c)
    _enforce(c, user, "view", ctx)
    body, groups = await run_in_threadpool(c.c360.overview, user, ref)
    c.audit.record(
        "view_overview", user=user,
        detail=f"customer {body['customer']['fields'].get('customer_id') or '-'}; {len(body['loans'])} loan(s)",
        target=",".join(str(l["fields"].get("loan_account_number")) for l in body["loans"])[:2000],
        result_count=len(body["loans"]), **ctx,
    )
    return body


@router.get("/customers/{ref}/sections/{key}", tags=["customer"])
async def section(
    ref: str, key: str, request: Request,
    loan_ref: str | None = Query(default=None, max_length=4096),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1),
    sort: str | None = Query(default=None, max_length=64, pattern=r"^[a-z0-9_]+$"),
    dir: Literal["asc", "desc"] = "desc",
    filter_field: str | None = Query(default=None, max_length=64, pattern=r"^[a-z0-9_]+$"),
    filter_value: str | None = Query(default=None, max_length=128),
    user: User = Depends(require("view_customer")),
    c: Container = Depends(get_container),
) -> dict:
    if page_size > c.settings.max_page_size:
        raise ApiError(400, "invalid_query", f"page_size may not exceed {c.settings.max_page_size}.", field="page_size")
    if bool(filter_field) != bool(filter_value):
        raise ApiError(400, "invalid_query", "filter_field and filter_value must be given together.", field="filter_field")
    ctx = _ctx(request, c)
    _enforce(c, user, "view", ctx)
    body, target = await run_in_threadpool(
        lambda: c.c360.section(user, ref, key, loan_ref=loan_ref, page=page, page_size=page_size, sort=sort,
                               direction=dir, filter_field=filter_field, filter_value=filter_value)
    )
    c.audit.record("view_section", user=user, detail=f"{key} page {page}",
                   target=",".join(str(p) for g in target for p in g)[:2000], result_count=len(body["rows"]), **ctx)
    return body


# ==================================================================== calls ==
@router.get("/calls", tags=["calls"])
async def calls(
    request: Request,
    ref: str = Query(min_length=1, max_length=8192, description="calls_ref from the overview or search response"),
    date: str | None = Query(default=None, max_length=10, description="YYYY-MM-DD"),
    month: str | None = Query(default=None, max_length=7, description="YYYY-MM"),
    start: str | None = Query(default=None, max_length=10, description="YYYY-MM-DD, with end: inclusive range"),
    end: str | None = Query(default=None, max_length=10, description="YYYY-MM-DD"),
    user: User = Depends(require("view_customer")),
    c: Container = Depends(get_container),
) -> dict:
    period = parse_period(date, month, start, end)
    ctx = _ctx(request, c)
    _enforce(c, user, "view", ctx)
    body = await run_in_threadpool(c.calls.list_calls, user, ref, period)
    c.audit.record(
        "view_calls", user=user,
        detail=f"calls {period.kind}{' ' + period.value if period.value else ''}: "
               f"{body['summary']['total_calls']} call(s), {body['summary']['recordings']} recording(s)",
        target=",".join(body["accounts"])[:2000], result_count=body["summary"]["recordings"], **ctx,
    )
    return body


@router.get("/calls/transcript", tags=["calls"])
async def call_transcript(
    request: Request,
    call_ref: str = Query(min_length=1, max_length=8192),
    user: User = Depends(require("view_customer")),
    c: Container = Depends(get_container),
) -> dict:
    ctx = _ctx(request, c)
    _enforce(c, user, "view", ctx)
    body, call_id = await run_in_threadpool(c.calls.transcript, user, call_ref)
    c.audit.record("view_transcript", user=user, detail=f"transcript {body['status']}",
                   target=f"cdr_outcomes.id={call_id}", result_count=1 if body["available"] else 0, **ctx)
    return body


@router.get("/calls/agent-performance", tags=["calls"])
async def call_agent_performance(
    request: Request,
    call_ref: str = Query(min_length=1, max_length=8192),
    user: User = Depends(require("view_customer")),
    c: Container = Depends(get_container),
) -> dict:
    """The APR (apr_records) row of the agent who handled this call, for the call's date."""
    ctx = _ctx(request, c)
    _enforce(c, user, "view", ctx)
    body = await run_in_threadpool(c.calls.agent_performance, user, call_ref)
    c.audit.record("view_apr", user=user, detail=f"APR {body['status']} {body.get('date') or ''}".strip(),
                   target=body.get("agent_id") or body.get("agent_name"),
                   result_count=1 if body["status"] == "found" else 0, **ctx)
    return body

# The access audit log and login history are served only by the Super Admin portal (superadmin_routes.py).
