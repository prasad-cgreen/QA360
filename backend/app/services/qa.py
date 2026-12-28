"""Call-quality audits: audit a call recording against the Quality Evaluation Sheet.

Data rules
  * The call's facts (account, campaign, recording, agent) are read from the PRODUCTION database
    (appcgreennewdb, read-only) via a signed call_ref, never taken from the browser.
  * Audits are written only to the app's own database (cgreeninternalworkdb: c360_qa_* tables).
  * Isolation: every query below filters on auditor_id = the signed-in user. There is no code path
    that reads another auditor's audits, so a guessed id simply comes back "not found".
  * One audit per auditor per recording (unique key); a repeated submit with the same submission_id
    returns the stored audit instead of failing, so a double click can't create duplicates.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.errors import ApiError
from app.core.security import RefSigner
from app.datasource.base import money_str
from app.db.appdb import AUDIT_ACTIVE, AUDIT_EDITED, AppDB, QAAudit, QAAuditAnswer, QAAuditSection, User, utcnow
from app.services import qa_form
from app.services.calls import CallsService, valid_recording_url
from app.services.normalize import NormalizedQuery
from app.services.qa_export import ExportRow
from app.services.tl_names import TLNames, name_key

log = logging.getLogger(__name__)

INDIA = timezone(timedelta(hours=5, minutes=30), "IST")  # audit dates are the QA team's local dates
MAX_EXPORT_ROWS = 20_000
MAX_EXPORT_DAYS = 400
MAX_DOSSIER_LOOKUPS = 100  # accounts per export looked up for audits saved without POS/TOS
MAX_UPDATES = 1  # an auditor may correct a submitted audit once; after that it's locked
DOSSIER_LOOKUP_CHUNK = 20  # accounts per dossier search (keeps each search well under its row cap)


def today_india() -> date:
    return datetime.now(INDIA).date()


def recording_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode()).hexdigest()


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # app-DB times come back aware (India time)


def _iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return _aware(v).isoformat()  # type: ignore[union-attr]
    return v.isoformat() if isinstance(v, date) else str(v)


def _as_date(v: Any) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _clean(v: Any, limit: int) -> str | None:
    s = " ".join(str(v).split()) if v not in (None, "") else ""
    return s[:limit] or None


def _money(v: Any) -> Decimal | None:
    """An amount as stored in DECIMAL(15,2); anything unparsable or out of range is dropped (never fails a submit)."""
    s = money_str(v)
    if s is None:
        return None
    d = Decimal(s)
    return d if abs(d) < Decimal("1e13") else None



@dataclass
class AuditInput:
    """What the auditor enters (validated by the API layer's model, re-checked here)."""
    tl_name: str
    answers: dict[str, str]
    summary: str
    submission_id: str
    actual_disposition: str | None = None
    committed_date: date | None = None
    intent_score: str | int | None = None  # a range from qa_form.SCORE_BANDS (legacy 1-10 accepted)
    capability_score: str | int | None = None  # "Ability score"
    fatal: bool = False


def _validated(inp: AuditInput, tl_names: TLNames, keep_tl: str | None = None,
               ) -> tuple[str, str, qa_form.Score, str | None, str | None]:
    """keep_tl: the TL already on the audit being edited; still accepted after it was taken off the list."""
    tl = tl_names.resolve(inp.tl_name or "")
    if tl is None and keep_tl and name_key(keep_tl) == name_key(inp.tl_name or ""):
        tl = keep_tl
    if tl is None:
        raise ApiError(400, "invalid_query", "Choose the TL name from the list (or add it to the list first).",
                       field="tl_name")
    summary = (inp.summary or "").strip()
    if not summary:
        raise ApiError(400, "invalid_query", "Write the audit summary / feedback.", field="summary")
    if len(summary) > 5000:
        raise ApiError(400, "invalid_query", "The summary may not exceed 5000 characters.", field="summary")
    bands = []
    for name in ("intent_score", "capability_score"):
        try:
            bands.append(qa_form.band_for(getattr(inp, name)))
        except ValueError as exc:
            raise ApiError(400, "invalid_query", str(exc), field=name) from None
    try:
        sc = qa_form.score(inp.answers or {}, fatal=bool(inp.fatal))
    except ValueError as exc:
        raise ApiError(400, "invalid_query", str(exc), field="answers") from None
    return tl, summary, sc, bands[0], bands[1]


class QAService:
    FACTS_TTL_S = 900  # the form loads the facts; the submit a few minutes later reuses them (no 2nd APR query)

    def __init__(self, appdb: AppDB, calls: CallsService, signer: RefSigner, tl_names: TLNames | None = None) -> None:
        self.db = appdb
        self.calls = calls
        self.signer = signer
        self.tl_names = tl_names or TLNames(appdb)
        self._facts: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
        self._facts_lock = threading.Lock()

    # ------------------------------------------------------------ call facts --
    def call_facts(self, user: User, call_ref: str) -> dict[str, Any]:
        """The audited call as recorded in the production DB, plus its agent from apr_records."""
        ref = self.signer.verify(call_ref, user.id, "call")  # always verified, cache or not
        if ref.get("c") and ref.get("acc") and ref.get("url") is None:
            # a listed unanswered call without a recording: there is nothing to listen to and score
            raise ApiError(400, "no_recording", "This call has no recording, so it can't be audited.",
                           field="call_ref")
        url = valid_recording_url(ref.get("url"))
        if url is None or not ref.get("acc"):
            raise ApiError(400, "invalid_query", "This call link is out of date. Search the account again.",
                           field="call_ref")
        key = (user.id, recording_hash(url))
        now = time.monotonic()
        with self._facts_lock:
            hit = self._facts.get(key)
            if hit and now - hit[0] < self.FACTS_TTL_S:
                return dict(hit[1])
            if len(self._facts) > 2000:
                self._facts = {k: v for k, v in self._facts.items() if now - v[0] < self.FACTS_TTL_S}
        facts = self._load_facts(user, call_ref, ref, url)
        with self._facts_lock:
            self._facts[key] = (now, facts)
        return dict(facts)

    def _load_facts(self, user: User, call_ref: str, ref: dict[str, Any], url: str) -> dict[str, Any]:
        keys = [(int(cid), dc) for cid, dc in ref["c"]]
        emp = _clean(ref.get("emp"), 64)
        agent = _clean(ref.get("ag"), 128)
        source, apr_status = "cdr_outcomes", "not_checked"
        try:
            apr = self.calls.agent_performance(user, call_ref)
            apr_status = apr["status"]
            if apr_status == "found":
                emp = _clean(apr.get("agent_id"), 64) or emp
                agent = _clean(apr.get("agent_name"), 128) or agent
                source = "apr_records"
        except ApiError as exc:  # APR table not configured / unreachable: keep the call's own agent fields
            log.warning("APR lookup failed for a QA audit: %s", exc.code)
            apr_status = "unavailable"
        return {
            "account_id": str(ref["acc"]).strip(),
            "customer_name": _clean(ref.get("n"), 255),
            "dossier_code": _clean(keys[0][1], 64),
            "cdr_id": keys[0][0],
            "cdr_ids": ",".join(str(k[0]) for k in keys)[:255],
            "recording_url": url,
            "call_date": _as_date(ref.get("d")),
            "call_time": _clean(ref.get("t"), 16),
            "employee_id": emp,
            "agent_name": agent,
            "agent_source": source,
            "apr_status": apr_status,
            "process_name": _clean(ref.get("camp"), 255),
            "agent_disposition": _clean(ref.get("disp"), 255),
            # dossier.portfolio_outstanding / dossier.loan_amount of the loan (signed with the call link)
            "pos_amount": _money(ref.get("pos")),
            "tos_amount": _money(ref.get("tos")),
        }

    def context(self, user: User, call_ref: str) -> dict[str, Any]:
        """Everything the audit form shows above the questions, and this auditor's earlier audit of the call."""
        facts = self.call_facts(user, call_ref)
        existing = self._find_by_recording(user.id, recording_hash(facts["recording_url"]))
        return {
            "call": {k: _iso(v) if isinstance(v, date) else money_str(v) if isinstance(v, Decimal) else v
                     for k, v in facts.items() if k not in ("dossier_code", "cdr_id", "cdr_ids")},
            "auditor": {"username": user.username, "name": user.display_name},
            "audit_date": today_india().isoformat(),
            "existing": self.get(user, existing.id) if existing else None,
        }

    # ------------------------------------------------------------------ write --
    def create(self, user: User, call_ref: str, inp: AuditInput) -> tuple[dict[str, Any], bool]:
        """Returns (audit, created). Created is False when this exact submission was already stored."""
        tl, summary, sc, intent, capability = _validated(inp, self.tl_names)
        facts = self.call_facts(user, call_ref)
        rh = recording_hash(facts["recording_url"])
        existing = self._find_by_recording(user.id, rh)
        if existing is not None:
            return self._duplicate(user, existing, inp.submission_id)
        now = utcnow()
        audit = QAAudit(
            auditor_id=user.id, auditor_username=user.username, auditor_name=user.display_name,
            submission_id=inp.submission_id, form_version=qa_form.FORM_VERSION, recording_hash=rh,
            **{k: v for k, v in facts.items() if k != "apr_status"},
            tl_name=tl, summary=summary, audit_date=today_india(), created_at=now, updated_at=now,
        )
        self._apply_extras(audit, inp, intent, capability)
        self._apply_score(audit, sc)
        with self.db.session() as ses:
            ses.add(audit)
            try:
                ses.flush()  # assigns audit.id
                self._add_children(ses, audit, sc)
                ses.commit()
            except IntegrityError:  # raced with another submit of the same recording
                ses.rollback()
                existing = self._find_by_recording(user.id, rh)
                if existing is None:
                    raise
                return self._duplicate(user, existing, inp.submission_id)
        return audit_json(audit, sc), True  # built from what was just stored: no extra round trips

    def _duplicate(self, user: User, existing: QAAudit, submission_id: str) -> tuple[dict[str, Any], bool]:
        if existing.submission_id == submission_id:
            return self.get(user, existing.id), False
        raise ApiError(409, "already_audited",
                       f"You already audited this recording on {existing.audit_date:%d %b %Y}. "
                       "Open it to update the audit instead.")

    def update(self, user: User, audit_id: int, inp: AuditInput) -> dict[str, Any]:
        """Update a submitted audit, once. Nothing is overwritten: the submitted row is kept as status Edited
        (history, with its own sections and answers) and the update is stored as a NEW row, status Active,
        original_id = the submitted row. Returns the new row; it can't be updated again."""
        with self.db.session() as ses:
            orig = ses.scalar(select(QAAudit).where(*_mine_active(user), QAAudit.id == audit_id))
            if orig is None:
                raise ApiError(404, "not_found", "This audit doesn't exist or isn't yours.")
            if not can_update(orig):
                raise _locked()
            tl, summary, sc, intent, capability = _validated(inp, self.tl_names, keep_tl=orig.tl_name)
            copied = {c.key: getattr(orig, c.key) for c in QAAudit.__table__.columns if c.key not in _VERSION_COLS}
            # Retire the submitted row only if it is still Active and unused: of two updates sent at once
            # (double click, two tabs) exactly one gets past this row lock; the other is refused.
            claimed = ses.execute(
                update(QAAudit)
                .where(*_mine_active(user), QAAudit.id == orig.id, QAAudit.update_count < MAX_UPDATES)
                .values(status=AUDIT_EDITED, active_slot=None, update_count=QAAudit.update_count + 1)
                .execution_options(synchronize_session=False)
            ).rowcount
            if claimed != 1:
                ses.rollback()
                raise _locked()
            audit = QAAudit(**copied)  # the call, auditor and first-submitted date/time stay as submitted
            audit.status, audit.active_slot, audit.original_id = AUDIT_ACTIVE, 1, orig.id
            audit.update_count = (orig.update_count or 0) + 1
            audit.form_version, audit.tl_name, audit.summary, audit.updated_at = (
                qa_form.FORM_VERSION, tl, summary, utcnow())
            self._apply_extras(audit, inp, intent, capability)
            self._apply_score(audit, sc)
            ses.add(audit)
            try:
                ses.flush()  # assigns audit.id
            except IntegrityError:  # another update of the same original won the race
                ses.rollback()
                raise _locked() from None
            self._add_children(ses, audit, sc)
            ses.commit()
        return audit_json(audit, sc)

    def delete(self, user: User, audit_id: int) -> QAAudit:
        """Deletes the current (Active) version; Edited versions before it stay as history."""
        with self.db.session() as ses:
            audit = ses.scalar(select(QAAudit).where(*_mine_active(user), QAAudit.id == audit_id))
            if audit is None:
                raise ApiError(404, "not_found", "This audit doesn't exist or isn't yours.")
            for model in (QAAuditAnswer, QAAuditSection):
                ses.execute(delete(model).where(model.audit_id == audit_id, model.auditor_id == user.id))
            ses.execute(delete(QAAudit).where(QAAudit.id == audit_id, QAAudit.auditor_id == user.id))
            ses.commit()
            return audit

    @staticmethod
    def _apply_extras(audit: QAAudit, inp: AuditInput, intent: str | None, capability: str | None) -> None:
        audit.actual_disposition = _clean(inp.actual_disposition, 255)
        audit.committed_date = inp.committed_date
        audit.intent_band, audit.capability_band = intent, capability
        audit.intent_score = audit.capability_score = None  # the ranges replace the legacy 1-10 numbers
        audit.fatal = bool(inp.fatal)

    @staticmethod
    def _apply_score(audit: QAAudit, sc: qa_form.Score) -> None:
        audit.max_marks, audit.obtained_marks = sc.max_marks, sc.obtained_marks
        audit.percentage, audit.grade = sc.percentage, sc.grade

    @staticmethod
    def _add_children(ses, audit: QAAudit, sc: qa_form.Score) -> None:  # noqa: ANN001
        ses.add_all([
            QAAuditAnswer(audit_id=audit.id, auditor_id=audit.auditor_id, question_key=a.key,
                          section_key=a.section_key, position=a.position, question=a.question, answer=a.answer,
                          assigned_marks=a.assigned_marks, obtained_marks=a.obtained_marks)
            for a in sc.answers
        ])
        ses.add_all([
            QAAuditSection(audit_id=audit.id, auditor_id=audit.auditor_id, section_key=s.key, position=s.position,
                           title=s.title, max_marks=s.max_marks, obtained_marks=s.obtained_marks,
                           percentage=s.percentage)
            for s in sc.sections
        ])

    # ------------------------------------------------------------------- read --
    def _find_by_recording(self, auditor_id: int, rh: str) -> QAAudit | None:
        with self.db.session() as ses:
            return ses.scalar(select(QAAudit).where(QAAudit.auditor_id == auditor_id, QAAudit.recording_hash == rh,
                                                    QAAudit.status == AUDIT_ACTIVE))

    def get(self, user: User, audit_id: int) -> dict[str, Any]:
        with self.db.session() as ses:
            audit = ses.scalar(select(QAAudit).where(*_mine_active(user), QAAudit.id == audit_id))
            if audit is None:
                raise ApiError(404, "not_found", "This audit doesn't exist or isn't yours.")
            answers = ses.scalars(select(QAAuditAnswer).where(
                QAAuditAnswer.audit_id == audit_id, QAAuditAnswer.auditor_id == user.id)).all()
            sections = ses.scalars(select(QAAuditSection).where(
                QAAuditSection.audit_id == audit_id, QAAuditSection.auditor_id == user.id)
                .order_by(QAAuditSection.position)).all()
        return _full_json(
            audit,
            {a.question_key: a.answer for a in answers},
            [{"key": s.section_key, "title": s.title, "max_marks": s.max_marks, "obtained_marks": s.obtained_marks,
              "percentage": float(s.percentage)} for s in sections],
        )

    def list(self, user: User, date_from: date | None, date_to: date | None, page: int,
             page_size: int) -> dict[str, Any]:
        conds = list(_mine_active(user))
        if date_from:
            conds.append(QAAudit.audit_date >= date_from)
        if date_to:
            conds.append(QAAudit.audit_date <= date_to)
        with self.db.session() as ses:
            total, avg = ses.execute(select(func.count(QAAudit.id), func.avg(QAAudit.percentage)).where(*conds)).one()
            rows = ses.scalars(
                select(QAAudit).where(*conds).order_by(QAAudit.audit_date.desc(), QAAudit.id.desc())
                .offset((page - 1) * page_size).limit(page_size + 1)
            ).all()
        return {
            "rows": [audit_summary_json(a) for a in rows[:page_size]],
            "page": page, "page_size": page_size, "has_more": len(rows) > page_size,
            "total": int(total or 0),
            "average_percentage": round(float(avg), 2) if avg is not None else None,
        }

    def ai_dispositions(self, audits: list[QAAudit]) -> dict[int, str]:
        """audit id → transcriptions.final_disposition of the audited call, read now from the production database.

        Looked up at export time, not stored with the audit: it then also covers audits saved before this column
        existed, and transcripts that finished after the audit. Every stored copy of the call (cdr_ids, newest
        first) is tried. If the database can't be reached, the column is left empty and the export still works.
        """
        per_audit: dict[int, list[int]] = {}
        calls: list[tuple[int, str | None]] = []
        for a in audits:
            ids = [int(x) for x in (a.cdr_ids or "").split(",") if x.strip().isdigit()] or [int(a.cdr_id)]
            per_audit[a.id] = ids
            calls += [(cid, a.dossier_code if cid == a.cdr_id else None) for cid in ids]
        if not calls:
            return {}
        try:
            found = self.calls.ds.final_dispositions(calls)
        except Exception as exc:  # noqa: BLE001 - optional column; never fail the export over it
            log.warning("AI disposition lookup failed for the audit export: %s", type(exc).__name__)
            return {}
        out: dict[int, str] = {}
        for audit_id, ids in per_audit.items():
            value = next((found[cid] for cid in ids if found.get(cid)), None)
            if value:
                out[audit_id] = str(value)
        return out

    def dossier_amounts(self, accounts: list[str]) -> dict[str, tuple[Decimal | None, Decimal | None]]:
        """Loan account (upper-case) → (POS, TOS) read now from the dossier, for audits saved before the amounts
        were recorded with the audit. Same lookup as the dashboard's loan search (config/schema_mapping.yaml:
        POS = portfolio_outstanding, TOS = loan_amount). On any failure the amounts are just left empty."""
        wanted = list(dict.fromkeys(str(a).strip() for a in accounts if a and str(a).strip()))[:MAX_DOSSIER_LOOKUPS]
        out: dict[str, tuple[Decimal | None, Decimal | None]] = {}
        try:
            for i in range(0, len(wanted), DOSSIER_LOOKUP_CHUNK):
                chunk = wanted[i:i + DOSSIER_LOOKUP_CHUNK]
                keys = {a.upper() for a in chunk}
                variants = tuple(dict.fromkeys(v for a in chunk for v in (a, a.upper())))
                found = self.calls.ds.search(NormalizedQuery("loan", chunk[0].upper(), variants), 2 * len(chunk))
                for cust in found.customers:
                    for loan in cust.loans:  # newest allocation first
                        acct = str(loan.fields.get("loan_account_number") or "").strip().upper()
                        if acct in keys and acct not in out:
                            out[acct] = (_money(loan.fields.get("outstanding_balance")),
                                         _money(loan.fields.get("sanctioned_amount")))
        except Exception as exc:  # noqa: BLE001 - optional columns; never fail the export over them
            log.warning("Dossier POS/TOS lookup failed for the audit export: %s", type(exc).__name__)
        return out

    def export_rows(self, user: User, date_from: date, date_to: date) -> list[ExportRow]:
        """The signed-in auditor's own audits, for their .xlsx export."""
        return self._export_rows(_mine_active(user), date_from, date_to)

    def admin_export_rows(self, auditor_id: int | None, date_from: date, date_to: date) -> list[ExportRow]:
        """QA Admin: one auditor's audits (auditor_id) or every auditor's (None), same rows as the auditor export."""
        return self._export_rows(_active(auditor_id), date_from, date_to)

    def _export_rows(self, conds: tuple, date_from: date, date_to: date) -> list[ExportRow]:
        if (date_to - date_from).days > MAX_EXPORT_DAYS:
            raise ApiError(400, "invalid_query", "Export at most one year at a time.", field="start")
        with self.db.session() as ses:
            audits = ses.scalars(
                select(QAAudit).where(*conds, QAAudit.audit_date >= date_from, QAAudit.audit_date <= date_to)
                .order_by(QAAudit.audit_date, QAAudit.auditor_name, QAAudit.id).limit(MAX_EXPORT_ROWS + 1)
            ).all()
            if len(audits) > MAX_EXPORT_ROWS:
                raise ApiError(400, "invalid_query", "Too many audits for one file. Choose a shorter period.",
                               field="start")
            answers: dict[int, dict[str, str]] = {a.id: {} for a in audits}
            ids = list(answers)
            for i in range(0, len(ids), 1000):
                for row in ses.scalars(select(QAAuditAnswer).where(QAAuditAnswer.audit_id.in_(ids[i:i + 1000]))):
                    answers[row.audit_id][row.question_key] = row.answer
        ai = self.ai_dispositions(list(audits))
        # POS/TOS are stored with the audit; older audits (saved without them) are looked up in the dossier.
        legacy = self.dossier_amounts([a.account_id for a in audits if a.pos_amount is None and a.tos_amount is None])
        rows = []
        for a in audits:
            stored = a.pos_amount is not None or a.tos_amount is not None
            pos, tos = (a.pos_amount, a.tos_amount) if stored else legacy.get(a.account_id.strip().upper(), (None, None))
            rows.append(ExportRow(a, answers[a.id], ai.get(a.id), pos, tos, intent_band(a), capability_band(a)))
        return rows

    # ------------------------------------------------------------ QA Admin --
    # Read-only views over EVERY auditor's current (Active) audits, for the head of the QA team. Callers must
    # have checked the admin (app.api.deps.current_qa_admin); nothing here writes.
    def admin_auditors(self) -> list[dict[str, Any]]:
        """QA auditors to pick from: every QA account, plus anyone else who has audits."""
        with self.db.session() as ses:
            users = {u.id: u for u in ses.scalars(select(User).where(User.role.in_(QA_ROLES)))}
            have = set(ses.scalars(select(QAAudit.auditor_id).where(QAAudit.status == AUDIT_ACTIVE).distinct()))
            for u in ses.scalars(select(User).where(User.id.in_(have - set(users)))) if have - set(users) else []:
                users[u.id] = u
        return sorted(({"id": u.id, "username": u.username, "name": u.display_name, "active": bool(u.is_active)}
                       for u in users.values()), key=lambda a: (a["name"] or a["username"]).casefold())

    def admin_summary(self, date_from: date | None, date_to: date | None,
                      heads: frozenset[str] = frozenset()) -> dict[str, Any]:
        """Per-auditor performance in the period: audits, average %, grades, fatal calls, first/last audit date.
        The QA head(s) (``heads``: lowercase usernames) come first, then everyone else, most audits first."""
        conds = [*_active(None), *_period(date_from, date_to)]
        with self.db.session() as ses:
            per = ses.execute(
                select(QAAudit.auditor_id, func.count(QAAudit.id), func.avg(QAAudit.percentage),
                       func.sum(case((QAAudit.fatal.is_(True), 1), else_=0)),
                       func.min(QAAudit.audit_date), func.max(QAAudit.audit_date))
                .where(*conds).group_by(QAAudit.auditor_id)).all()
            grades: dict[int, dict[str, int]] = {}
            for aid, grade, n in ses.execute(select(QAAudit.auditor_id, QAAudit.grade, func.count(QAAudit.id))
                                             .where(*conds).group_by(QAAudit.auditor_id, QAAudit.grade)):
                grades.setdefault(aid, {})[grade] = int(n)
            total, avg, fatal = ses.execute(select(
                func.count(QAAudit.id), func.avg(QAAudit.percentage),
                func.sum(case((QAAudit.fatal.is_(True), 1), else_=0))).where(*conds)).one()
        stats = {aid: (n, a, f, first, last) for aid, n, a, f, first, last in per}
        rows = []
        for au in self.admin_auditors():
            n, a, f, first, last = stats.get(au["id"], (0, None, 0, None, None))
            rows.append({
                **au, "audits": int(n), "average_percentage": _pct(a), "fatal": int(f or 0),
                "grades": {g: grades.get(au["id"], {}).get(g, 0) for g in qa_form.GRADES},
                "first_audit_date": _iso(first), "last_audit_date": _iso(last),
                "is_head": au["username"].lower() in heads,
            })
        rows.sort(key=lambda r: (not r["is_head"], -r["audits"], (r["name"] or r["username"]).casefold()))
        return {
            "start": _iso(date_from), "end": _iso(date_to),
            "total": int(total or 0), "average_percentage": _pct(avg), "fatal": int(fatal or 0),
            "auditors_with_audits": sum(1 for r in rows if r["audits"]),
            "auditors": rows,
        }

    def admin_list(self, auditor_id: int | None, date_from: date | None, date_to: date | None, page: int,
                   page_size: int) -> dict[str, Any]:
        """Every auditor's audits (or one auditor's), newest first, with who audited each."""
        conds = [*_active(auditor_id), *_period(date_from, date_to)]
        with self.db.session() as ses:
            total, avg = ses.execute(select(func.count(QAAudit.id), func.avg(QAAudit.percentage)).where(*conds)).one()
            rows = ses.scalars(
                select(QAAudit).where(*conds).order_by(QAAudit.audit_date.desc(), QAAudit.id.desc())
                .offset((page - 1) * page_size).limit(page_size + 1)
            ).all()
        return {
            "rows": [{**audit_summary_json(a), "auditor_id": a.auditor_id, "auditor_username": a.auditor_username,
                      "auditor_name": a.auditor_name} for a in rows[:page_size]],
            "page": page, "page_size": page_size, "has_more": len(rows) > page_size,
            "total": int(total or 0), "average_percentage": _pct(avg),
        }


# Roles whose accounts audit calls (listed in the QA Admin panel even before their first audit).
QA_ROLES = ("qa_auditor", "qa_admin")


def _active(auditor_id: int | None) -> tuple:
    """Current (Active) audits of one auditor, or of all auditors (None)."""
    if auditor_id is None:
        return (QAAudit.status == AUDIT_ACTIVE,)
    return QAAudit.auditor_id == auditor_id, QAAudit.status == AUDIT_ACTIVE


def _period(date_from: date | None, date_to: date | None) -> list:
    return ([QAAudit.audit_date >= date_from] if date_from else []) + ([QAAudit.audit_date <= date_to] if date_to else [])


def _pct(v: Any) -> float | None:
    return round(float(v), 2) if v is not None else None


# Set per version, never copied from the submitted row to the updated one.
_VERSION_COLS = {"id", "status", "original_id", "active_slot", "update_count", "updated_at"}


def _mine_active(user: User) -> tuple:
    """This auditor's current audits: Edited (superseded) versions are history and appear nowhere."""
    return QAAudit.auditor_id == user.id, QAAudit.status == AUDIT_ACTIVE


def can_update(a: QAAudit) -> bool:
    return (a.status or AUDIT_ACTIVE) == AUDIT_ACTIVE and (a.update_count or 0) < MAX_UPDATES


def _locked() -> ApiError:
    return ApiError(409, "update_limit",
                    "This audit has already been updated once and can't be changed again.")


def _full_json(audit: QAAudit, answers: dict[str, str], sections: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        **audit_summary_json(audit),
        "summary": audit.summary,
        "recording_url": audit.recording_url,
        "call_time": audit.call_time,
        "agent_source": audit.agent_source,
        "agent_disposition": audit.agent_disposition,
        "pos_amount": money_str(audit.pos_amount),
        "tos_amount": money_str(audit.tos_amount),
        "actual_disposition": audit.actual_disposition,
        "committed_date": _iso(audit.committed_date),
        "intent_score": intent_band(audit),
        "capability_score": capability_band(audit),
        "fatal": bool(audit.fatal),
        "form_version": audit.form_version,
        "auditor_name": audit.auditor_name,
        "answers": answers,
        "sections": sections,
    }


def _band(band: str | None, legacy: int | None) -> str | None:
    try:
        return band or qa_form.band_for(legacy)
    except ValueError:
        return None


def intent_band(a: QAAudit) -> str | None:
    """The Intent score range (audits from before 2026-12-03 hold a 1-10 number: mapped to its range)."""
    return _band(a.intent_band, a.intent_score)


def capability_band(a: QAAudit) -> str | None:
    return _band(a.capability_band, a.capability_score)


def audit_json(audit: QAAudit, sc: qa_form.Score) -> dict[str, Any]:
    """The stored audit, from the objects just written (same shape as QAService.get)."""
    return _full_json(
        audit,
        {a.key: a.answer for a in sc.answers},
        [{"key": s.key, "title": s.title, "max_marks": s.max_marks, "obtained_marks": s.obtained_marks,
          "percentage": float(s.percentage)} for s in sc.sections],
    )


def audit_summary_json(a: QAAudit) -> dict[str, Any]:
    pct = a.percentage if isinstance(a.percentage, Decimal) else Decimal(str(a.percentage))
    return {
        "id": a.id,
        "audit_date": _iso(a.audit_date),
        "created_at": _iso(a.created_at),
        "updated_at": _iso(a.updated_at),
        "account_id": a.account_id,
        "customer_name": a.customer_name,
        "call_date": _iso(a.call_date),
        "employee_id": a.employee_id,
        "agent_name": a.agent_name,
        "process_name": a.process_name,
        "tl_name": a.tl_name,
        "obtained_marks": a.obtained_marks,
        "max_marks": a.max_marks,
        "percentage": float(pct),
        "grade": a.grade,
        "fatal": bool(a.fatal),
        "update_count": a.update_count or 0,
        "can_update": can_update(a),
        "status": a.status or AUDIT_ACTIVE,
        "original_id": a.original_id,
    }
