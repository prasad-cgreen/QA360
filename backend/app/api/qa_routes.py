"""Call-quality audit API (/api/qa). Every endpoint needs the `qa_audit` permission and only ever touches
the signed-in auditor's own audits (see app.services.qa)."""
from __future__ import annotations

import re
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StringConstraints

from app.api.deps import Container, client_ip, get_container, require
from app.core.errors import ApiError
from app.db.appdb import User
from app.services import qa_form
from app.services.calls import parse_period
from app.services.qa import AuditInput
from app.services.qa_export import build_workbook

router = APIRouter(prefix="/api/qa", tags=["quality audit"])
QA = require("qa_audit")


def _ctx(request: Request, c: Container) -> dict:
    return {"ip": client_ip(request, c.settings), "user_agent": request.headers.get("user-agent")}


def _limit(c: Container, user: User, request: Request, kind: str, per_min: int) -> None:
    retry = c.limiter.hit(f"qa-{kind}:{user.id}", per_min, 60)
    if retry:
        c.audit.record("rate_limited", user=user, status="blocked", detail=f"qa {kind}", **_ctx(request, c))
        raise ApiError(429, "rate_limited", "You're going too fast. Please wait a moment.", retry_after=retry)


ScoreText = Annotated[str, StringConstraints(max_length=16)]


class AuditFields(BaseModel):
    tl_name: str = Field(min_length=1, max_length=64)
    answers: dict[str, str] = Field(max_length=64)
    summary: str = Field(min_length=1, max_length=5000)
    submission_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9-]+$")
    actual_disposition: str | None = Field(default=None, max_length=255)
    committed_date: date | None = None
    # One of the five score ranges ("9.0–10.0" … "1.0–2.9"); a whole number 1-10 is still accepted.
    intent_score: int | ScoreText | None = None
    capability_score: int | ScoreText | None = None
    fatal: bool = False

    def to_input(self) -> AuditInput:
        return AuditInput(**self.model_dump(include=set(AuditFields.model_fields)))


class CreateAuditBody(AuditFields):
    call_ref: str = Field(min_length=1, max_length=8192)


@router.get("/form")
async def form(_: User = Depends(QA), c: Container = Depends(get_container)) -> dict:
    """The questionnaire (sections, questions, marks), TL names and grade bands."""
    return {**qa_form.form_json(), "tl_names": await run_in_threadpool(c.qa.tl_names.names)}


# ------------------------------------------------------------ TL names --
# One list for all auditors (c360_qa_tl_names): any auditor can add a TL or take one off the list.
class TLNameBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)


@router.get("/tl-names")
async def tl_names(_: User = Depends(QA), c: Container = Depends(get_container)) -> dict:
    return {"tl_names": await run_in_threadpool(c.qa.tl_names.names, True)}


@router.post("/tl-names")
async def add_tl_name(body: TLNameBody, request: Request, response: Response, user: User = Depends(QA),
                      c: Container = Depends(get_container)) -> dict:
    _limit(c, user, request, "tl", 20)
    name, added = await run_in_threadpool(c.qa.tl_names.add, user, body.name)
    if added:
        response.status_code = 201
        c.audit.record("qa_tl_add", user=user, detail=f"TL name added: {name}", **_ctx(request, c))
    return {"name": name, "added": added, "tl_names": await run_in_threadpool(c.qa.tl_names.names)}


@router.delete("/tl-names")
async def remove_tl_name(request: Request, name: str = Query(min_length=1, max_length=128), user: User = Depends(QA),
                         c: Container = Depends(get_container)) -> dict:
    _limit(c, user, request, "tl", 20)
    removed = await run_in_threadpool(c.qa.tl_names.remove, user, name)
    c.audit.record("qa_tl_remove", user=user, detail=f"TL name removed: {removed}", **_ctx(request, c))
    return {"name": removed, "tl_names": await run_in_threadpool(c.qa.tl_names.names)}


@router.get("/context")
async def context(request: Request, call_ref: str = Query(min_length=1, max_length=8192),
                  user: User = Depends(QA), c: Container = Depends(get_container)) -> dict:
    """Audit information for a call (from the production DB + apr_records) and this auditor's earlier audit."""
    _limit(c, user, request, "read", c.settings.rate_view_per_minute)
    body = await run_in_threadpool(c.qa.context, user, call_ref)
    c.audit.record("qa_context", user=user, detail=f"audit context ({body['call']['agent_source']})",
                   target=body["call"]["account_id"], result_count=1 if body["existing"] else 0, **_ctx(request, c))
    return body


@router.post("/audits", status_code=201)
async def create_audit(body: CreateAuditBody, request: Request, response: Response, user: User = Depends(QA),
                       c: Container = Depends(get_container)) -> dict:
    _limit(c, user, request, "write", 30)
    audit, created = await run_in_threadpool(c.qa.create, user, body.call_ref, body.to_input())
    if created:
        c.audit.record("qa_submit", user=user, detail=f"audit #{audit['id']}: {audit['percentage']:.2f}% {audit['grade']}",
                       target=audit["account_id"], result_count=1, **_ctx(request, c))
    else:
        response.status_code = 200  # same submission repeated (double click / retry): nothing new stored
    return {"audit": audit, "created": created}


@router.get("/audits")
async def list_audits(
    request: Request,
    start: str | None = Query(default=None, max_length=10), end: str | None = Query(default=None, max_length=10),
    page: int = Query(default=1, ge=1, le=10_000), page_size: int = Query(default=25, ge=1, le=100),
    user: User = Depends(QA), c: Container = Depends(get_container),
) -> dict:
    period = parse_period(None, None, start, end)
    _limit(c, user, request, "read", c.settings.rate_view_per_minute)
    return await run_in_threadpool(c.qa.list, user, period.date_from, period.date_to, page, page_size)


@router.get("/audits/{audit_id}")
async def get_audit(audit_id: int, request: Request, user: User = Depends(QA),
                    c: Container = Depends(get_container)) -> dict:
    _limit(c, user, request, "read", c.settings.rate_view_per_minute)
    return {"audit": await run_in_threadpool(c.qa.get, user, audit_id)}


@router.put("/audits/{audit_id}")
async def update_audit(audit_id: int, body: AuditFields, request: Request, user: User = Depends(QA),
                       c: Container = Depends(get_container)) -> dict:
    _limit(c, user, request, "write", 30)
    audit = await run_in_threadpool(c.qa.update, user, audit_id, body.to_input())
    c.audit.record("qa_update", user=user,
                   detail=f"audit #{audit_id} → #{audit['id']}: {audit['percentage']:.2f}% {audit['grade']}",
                   target=audit["account_id"], result_count=1, **_ctx(request, c))
    return {"audit": audit}


@router.delete("/audits/{audit_id}", status_code=204)
async def delete_audit(audit_id: int, request: Request, user: User = Depends(QA),
                       c: Container = Depends(get_container)) -> Response:
    _limit(c, user, request, "write", 30)
    audit = await run_in_threadpool(c.qa.delete, user, audit_id)
    c.audit.record("qa_delete", user=user, detail=f"audit #{audit_id}", target=audit.account_id, **_ctx(request, c))
    return Response(status_code=204)


@router.get("/export")
async def export(
    request: Request,
    start: str = Query(min_length=10, max_length=10, description="YYYY-MM-DD (audit date, inclusive)"),
    end: str = Query(min_length=10, max_length=10, description="YYYY-MM-DD (audit date, inclusive)"),
    user: User = Depends(QA), c: Container = Depends(get_container),
) -> Response:
    """The signed-in auditor's audits with an audit date in [start, end], as the QA team's .xlsx sheet."""
    period = parse_period(None, None, start, end)
    _limit(c, user, request, "export", 10)
    rows = await run_in_threadpool(c.qa.export_rows, user, period.date_from, period.date_to)
    data = await run_in_threadpool(build_workbook, rows)
    c.audit.record("qa_export", user=user, detail=f"export {start}..{end}: {len(rows)} audit(s)",
                   result_count=len(rows), **_ctx(request, c))
    label = start if start == end else f"{start} to {end}"
    who = re.sub(r"[^A-Za-z0-9]+", "-", user.username).strip("-") or "auditor"
    filename = f"Quality Audit Sheet {label} {who}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "X-Audit-Count": str(len(rows))},
    )
