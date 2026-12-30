"""QA Admin panel API (/api/admin/*), for the head of the QA team.

Every endpoint depends on current_qa_admin: a regular app session (same sign-in as the auditors) whose account has
the qa_admin role AND is listed in QA_ADMIN_EMPLOYEE_CODES or was granted the panel in the Super Admin portal.
Anyone else gets 403 (logged as access_denied). The Super Admin portal shows the same data through
/api/superadmin/qa/* (app.api.superadmin_routes), which call the shared functions below.

Read-only: every auditor's current (Active) audits, a per-auditor performance summary, and the audits as .xlsx in
exactly the Quality Audit Sheet layout the auditors' own export uses (app.services.qa_export.build_workbook), for
one auditor or all of them. Each view and download is recorded in the access audit log.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.api.deps import Container, client_ip, current_qa_admin, get_container
from app.core.errors import ApiError
from app.db.appdb import User
from app.services.calls import parse_period
from app.services.qa_export import build_workbook

router = APIRouter(prefix="/api/admin", tags=["qa admin"])


def _ctx(request: Request, c: Container) -> dict:
    return {"ip": client_ip(request, c.settings), "user_agent": request.headers.get("user-agent")}


def _limit(c: Container, user: User, request: Request, kind: str, per_min: int) -> None:
    retry = c.limiter.hit(f"admin-{kind}:{user.id}", per_min, 60)
    if retry:
        c.audit.record("rate_limited", user=user, status="blocked", detail=f"admin {kind}", **_ctx(request, c))
        raise ApiError(429, "rate_limited", "You're going too fast. Please wait a moment.", retry_after=retry)


def _period_label(start: str | None, end: str | None) -> str:
    return "all dates" if not start else start if start == end else f"{start}..{end}"


def _auditor(c: Container, auditor_id: int | None) -> dict | None:
    if auditor_id is None:
        return None
    found = next((a for a in c.qa.admin_auditors() if a["id"] == auditor_id), None)
    if found is None:
        raise ApiError(404, "not_found", "No such QA auditor.")
    return found


# ----------------------------------------------------- shared with the Super Admin portal --
async def summary_for(c: Container, user: User, request: Request, start: str | None, end: str | None,
                      via: str = "") -> dict:
    period = parse_period(None, None, start, end)
    _limit(c, user, request, "read", c.settings.rate_view_per_minute)
    out = await run_in_threadpool(c.qa.admin_summary, period.date_from, period.date_to, c.auth.qa_admins.codes())
    c.audit.record("admin_view", user=user,
                   detail=f"QA performance {_period_label(start, end)}: {out['total']} audit(s){via}",
                   result_count=out["total"], **_ctx(request, c))
    return out


async def audits_for(c: Container, user: User, request: Request, start: str | None, end: str | None,
                     auditor_id: int | None, page: int, page_size: int) -> dict:
    period = parse_period(None, None, start, end)
    _limit(c, user, request, "read", c.settings.rate_view_per_minute)
    return await run_in_threadpool(c.qa.admin_list, auditor_id, period.date_from, period.date_to, page, page_size)


async def export_for(c: Container, user: User, request: Request, start: str, end: str, auditor_id: int | None,
                     via: str = "") -> Response:
    period = parse_period(None, None, start, end)
    _limit(c, user, request, "export", 10)
    who = await run_in_threadpool(_auditor, c, auditor_id)
    rows = await run_in_threadpool(c.qa.admin_export_rows, auditor_id, period.date_from, period.date_to)
    data = await run_in_threadpool(build_workbook, rows)
    scope = f"{who['username']}" if who else "all auditors"
    c.audit.record("admin_export", user=user, detail=f"export {start}..{end} ({scope}): {len(rows)} audit(s){via}",
                   target=who["username"] if who else None, result_count=len(rows), **_ctx(request, c))
    label = start if start == end else f"{start} to {end}"
    tag = re.sub(r"[^A-Za-z0-9]+", "-", who["username"]).strip("-") if who else "All-QA"
    filename = f"Quality Audit Sheet {label} {tag or 'auditor'}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "X-Audit-Count": str(len(rows))},
    )


# ------------------------------------------------------------------------- endpoints --
@router.get("/auditors")
async def auditors(request: Request, user: User = Depends(current_qa_admin),
                   c: Container = Depends(get_container)) -> dict:
    _limit(c, user, request, "read", c.settings.rate_view_per_minute)
    return {"auditors": await run_in_threadpool(c.qa.admin_auditors)}


@router.get("/summary")
async def summary(
    request: Request,
    start: str | None = Query(default=None, max_length=10), end: str | None = Query(default=None, max_length=10),
    user: User = Depends(current_qa_admin), c: Container = Depends(get_container),
) -> dict:
    """Per-auditor performance for the audit dates [start, end] (both or neither: all dates)."""
    return await summary_for(c, user, request, start, end)


@router.get("/audits")
async def audits(
    request: Request,
    start: str | None = Query(default=None, max_length=10), end: str | None = Query(default=None, max_length=10),
    auditor_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10_000), page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(current_qa_admin), c: Container = Depends(get_container),
) -> dict:
    """Every auditor's audits (or one auditor's: auditor_id), newest first."""
    return await audits_for(c, user, request, start, end, auditor_id, page, page_size)


@router.get("/export")
async def export(
    request: Request,
    start: str = Query(min_length=10, max_length=10, description="YYYY-MM-DD (audit date, inclusive)"),
    end: str = Query(min_length=10, max_length=10, description="YYYY-MM-DD (audit date, inclusive)"),
    auditor_id: int | None = Query(default=None, ge=1, description="one auditor; leave out for all auditors"),
    user: User = Depends(current_qa_admin), c: Container = Depends(get_container),
) -> Response:
    """The audits of one auditor, or of all auditors combined, as the QA team's .xlsx sheet (same layout as the
    auditors' own export; the "QA Name" column tells the auditors apart)."""
    return await export_for(c, user, request, start, end, auditor_id)
