"""Call Details: dialer calls (cdr_outcomes), their recordings, and transcripts (transcriptions).

Join keys (verified on live data, 2026-11-28):
  cdr_outcomes.account_id   = loan account number (same value as dossier.loan_account_number,
                              or the derived account key for older Kotak batches)
  transcriptions.cdr_case_id = cdr_outcomes.id   (varchar vs bigint: always bind the id as a string)

Clients never see raw row ids: a calls_ref is a signed list of account numbers, and a call_ref
is a signed call id, both bound to the user and expiring like every other ref.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import RefSigner
from app.datasource.base import DataSource, money_str, to_json_value
from app.db.appdb import User
from app.services.normalize import NormalizedQuery

CALL_TABLE = "cdr_outcomes"
TRANSCRIPT_TABLE = "transcriptions"
# The date filter applies to the day the call was made (cdr_outcomes.call_start_date, a DATE in India time),
# as the business requested on 2026-12-02. Before that it applied to created_at, the upload time, which can be
# days or weeks after the call (re-uploads). That made a call from 30 Nov appear under a 2 Dec filter.
# A DATE has no time zone, so the selected calendar day is compared directly.
DATE_FILTER_COLUMN = "call_start_date"
ANSWERED = "answered"  # cdr_outcomes.call_status values seen: Answered, Unanswered, Missed (and NULL)
UNANSWERED = "unanswered"
# Each listed recording is classified by call_status into one of the two categories the UI groups by:
# "answered" (call_status = Answered) or "unanswered" (anything else: Unanswered, plus the rare Missed/NULL row
# that has a recording). Live, 2026-11-27: Answered 25,749 rows (all recorded); Unanswered 237,952 rows, of
# which 852 (0.4%) carry a recording link and none has talk time.
CATEGORIES = (ANSWERED, UNANSWERED)
MAX_CALLS = 500  # calls fetched per request (newest first); more → truncated flag
MAX_ACCOUNTS = 60
MAX_COPIES = 10  # duplicate rows of one recording considered for its transcript


@dataclass(frozen=True)
class CallField:
    column: str
    label: str
    type: str = "text"


# The Call Details fields, in display order. Column names verified against information_schema;
# a column the connected database lacks (e.g. wrap_up_duration_dcold exists only on some
# servers) is reported as unavailable instead of failing the request.
CALL_FIELDS: tuple[CallField, ...] = (
    CallField("account_id", "Account ID"),
    CallField("employee_code", "Employee Code"),
    CallField("call_type", "Call Type"),
    CallField("connected_to_agent", "Agent"),
    CallField("campaign_name", "Campaign"),
    CallField("list_name", "List Name"),
    CallField("call_status", "Call Status", "status"),
    CallField("hangup_cause", "Hangup Cause"),  # dialer's hangup cause, e.g. "Normal Clearing"
    CallField("disposition_code", "Disposition Code"),
    CallField("disposition_name", "Disposition"),
    CallField("sub_disposition_code", "Sub-disposition Code"),
    CallField("sub_disposition_name", "Sub-disposition"),
    CallField("disposition_note", "Disposition Note", "long_text"),
    CallField("wrap_up_duration_dcold", "Wrap-up Duration (DC Old)", "duration"),
    CallField("call_start_date", "Call Date", "date"),  # the column the date filter applies to
    CallField("call_start_time", "Start Time", "duration"),
    CallField("answer_duration", "Answer Duration", "duration"),
    CallField("wrap_up_duration", "Wrap-up Duration", "duration"),
    CallField("recording_url", "Recording URL", "url"),
    CallField("created_at", "Uploaded On", "datetime"),  # upload time (IST wall clock); informational only
)
CALL_COLUMNS: tuple[str, ...] = tuple(f.column for f in CALL_FIELDS)

# Agent Performance Report (apr_records): one row per agent per working day, uploaded from the dialer's
# APR export. Linked to a call by apr_records.agent_id = cdr_outcomes.employee_code (e.g. "CNTR0428"),
# falling back to agent_name = connected_to_agent, and call_date = cdr_outcomes.call_start_date.
APR_TABLE = "apr_records"
APR_FIELDS: tuple[CallField, ...] = (
    CallField("total_calls", "Total Calls", "number"),
    CallField("answered_calls", "Answered Calls", "number"),
    CallField("abandoned_calls", "Abandoned Calls", "number"),
    CallField("customer_disconnect", "Customer Disconnects", "number"),
    CallField("connected_percentage", "Connected %", "percent"),
    CallField("total_talk_time", "Talk Time", "duration"),
    CallField("total_wrapup_time", "Wrap-up Time", "duration"),
    CallField("total_handling_time", "Handling Time", "duration"),
    CallField("total_pause_time", "Pause Time", "duration"),
    CallField("total_idle_time", "Idle Time", "duration"),
    CallField("total_login_duration", "Login Duration", "duration"),
    CallField("total_agent_ring_time", "Agent Ring Time", "duration"),
    CallField("avg_talk_time", "Avg Talk Time", "duration"),
    CallField("avg_wrapup_time", "Avg Wrap-up Time", "duration"),
    CallField("avg_handling_time", "Avg Handling Time", "duration"),
    CallField("pickup_time", "Pickup Time", "duration"),
    CallField("avg_pickup_time", "Avg Pickup Time", "duration"),
    CallField("first_login_time", "First Login", "duration"),
    CallField("last_logout_time", "Last Logout", "duration"),
)
APR_COLUMNS: tuple[str, ...] = tuple(f.column for f in APR_FIELDS)
APR_SESSION_COLUMNS = ("first_login_time", "last_logout_time", "total_login_duration", "total_calls")
# Without these the feature cannot work at all.
REQUIRED_CALL_COLUMNS = ("account_id", "call_status", "recording_url", DATE_FILTER_COLUMN)

_URL = re.compile(r"^https?://[^\s/?#]+\.[^\s/?#]+(?:[/?#]\S*)?$", re.IGNORECASE)
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def valid_recording_url(value: Any) -> str | None:
    """A playable http(s) link, or None. The column also holds placeholders such as "-" or "0"."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > 2048 or not _URL.match(url):
        return None
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return url


@dataclass(frozen=True)
class Period:
    kind: str  # all | date | month
    value: str | None
    date_from: date | None
    date_to: date | None

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "value": self.value,
            "from": self.date_from.isoformat() if self.date_from else None,
            "to": self.date_to.isoformat() if self.date_to else None,
            "column": f"{CALL_TABLE}.{DATE_FILTER_COLUMN}",
        }


def _parse_day(value: str, field: str) -> date:
    if not _DAY.match(value):
        raise ApiError(400, "invalid_query", "Enter dates as YYYY-MM-DD.", field=field)
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, "invalid_query", "That date doesn't exist.", field=field) from None
    _check_year(d.year, field)
    return d


def parse_period(day: str | None, month: str | None, start: str | None = None, end: str | None = None) -> Period:
    """One of: a day, a month (YYYY-MM), or an inclusive range (start..end); none = all dates."""
    if sum(bool(x) for x in (day, month, start or end)) > 1:
        raise ApiError(400, "invalid_query", "Choose one of: a date, a month, or a date range.", field="date")
    if start or end:
        if not (start and end):
            raise ApiError(400, "invalid_query", "A date range needs both a start and an end date.", field="start")
        a, b = _parse_day(start, "start"), _parse_day(end, "end")
        if a > b:
            raise ApiError(400, "invalid_query", "The start date is after the end date.", field="start")
        return Period("range", f"{start}..{end}", a, b)
    if day:
        if not _DAY.match(day):
            raise ApiError(400, "invalid_query", "Enter the date as YYYY-MM-DD.", field="date")
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise ApiError(400, "invalid_query", "That date doesn't exist.", field="date") from None
        _check_year(d.year, "date")
        return Period("date", day, d, d)
    if month:
        m = _MONTH.match(month)
        if not m:
            raise ApiError(400, "invalid_query", "Enter the month as YYYY-MM.", field="month")
        y, mo = int(m.group(1)), int(m.group(2))
        _check_year(y, "month")
        return Period("month", month, date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1]))
    return Period("all", None, None, None)


def _agent_value(v: Any) -> str | None:
    """employee_code / connected_to_agent, or None for the dialer's placeholders on unanswered calls."""
    s = str(v or "").strip()
    # seen live on unanswered calls: "0" (Predictive) and "No" (CustDial)
    return None if s.lower() in ("", "0", "-", "--", "---", "no", "none", "null", "na", "n/a") else s


def in_period(value: Any, period: Period) -> bool:
    """True when a call date (DATE, or a datetime/ISO string) falls within the period (always true for "all dates")."""
    if period.date_from is None or period.date_to is None:
        return True
    if isinstance(value, datetime):
        day = value.date()
    elif isinstance(value, date):
        day = value
    elif isinstance(value, str) and _DAY.match(value[:10]):
        try:
            day = date.fromisoformat(value[:10])
        except ValueError:
            return False
    else:
        return False  # no usable call date: can't prove it's in range, so never show it
    return period.date_from <= day <= period.date_to


def _check_year(year: int, field: str) -> None:
    if not 2000 <= year <= 2100:
        raise ApiError(400, "invalid_query", "Choose a year between 2000 and 2100.", field=field)


def sign_calls_ref(signer: RefSigner, user_id: int, accounts: list[Any], customer_name: Any = None,
                   amounts: dict[str, tuple[Any, Any]] | None = None) -> str | None:
    """`customer_name` and `amounts` (dossier) travel with the ref so a call audit records them without trusting
    the client. amounts: loan account number → (POS = portfolio_outstanding, TOS = loan_amount)."""
    accts = list(dict.fromkeys(str(a).strip() for a in accounts if a not in (None, "") and str(a).strip()))
    if not accts:
        return None
    payload: dict[str, Any] = {"a": accts[:MAX_ACCOUNTS]}
    name = str(customer_name).strip() if customer_name not in (None, "") else ""
    if name:
        payload["n"] = name[:255]
    amt = {}
    for acct, (pos, tos) in (amounts or {}).items():
        key = str(acct).strip().upper()
        pair = [money_str(pos), money_str(tos)]
        if key in {a.upper() for a in payload["a"]} and any(pair):
            amt[key] = pair
    if amt:
        payload["m"] = amt
    return signer.sign(payload, user_id, "calls")


def _amounts_for(ref: dict[str, Any], account: Any) -> list[str | None]:
    """[POS, TOS] the calls_ref carries for the call's account (cdr_outcomes.account_id = loan account number)."""
    pair = (ref.get("m") or {}).get(str(account or "").strip().upper())
    return list(pair) if isinstance(pair, list) and len(pair) == 2 else [None, None]


class CallsService:
    def __init__(self, ds: DataSource, signer: RefSigner, settings: Settings) -> None:
        self.ds = ds
        self.signer = signer
        self.s = settings

    def field_meta(self, missing: set[str]) -> list[dict[str, Any]]:
        return [
            {"key": f.column, "label": f.label, "type": f.type, "available": f.column not in missing,
             "source": f"{CALL_TABLE}.{f.column}"}
            for f in CALL_FIELDS
        ]

    # ------------------------------------------------------------- search --
    def account_only(self, user: User, nq: NormalizedQuery) -> dict[str, Any] | None:
        """A loan number with no dossier row but with dialer calls: still open its Call Details."""
        if nq.type != "loan":
            return None
        for v in nq.variants:
            if self.ds.account_has_calls(v):
                return {"account_number": v, "calls_ref": sign_calls_ref(self.signer, user.id, [v])}
        return None

    # -------------------------------------------------------------- calls --
    def list_calls(self, user: User, calls_ref: str, period: Period) -> dict[str, Any]:
        ref = self.signer.verify(calls_ref, user.id, "calls")
        accounts: list[str] = ref["a"]
        result = self.ds.calls(accounts, period.date_from, period.date_to, MAX_CALLS)
        missing = set(result.missing_columns)
        # The query already filters on the call date; this re-check guarantees that no row outside the selected
        # dates can ever reach the client, whatever the data source does.
        rows = [r for r in result.rows if in_period(r.get(DATE_FILTER_COLUMN), period)]
        answered = unanswered = 0
        # The same call is sometimes stored more than once (re-uploaded under another batch code): one
        # entry per recording link, newest row's details, and the transcript looked up across all copies.
        by_url: dict[str, dict[str, Any]] = {}
        # Unanswered calls with no recording link (the usual case: 99.6% of them). Listed so the Unanswered group
        # shows every unanswered call with its details; nothing to play, transcribe or audit. Re-uploaded copies
        # of one call share account, date and start time, so that is the merge key.
        unrec: dict[tuple[Any, ...], dict[str, Any]] = {}
        answered_only = self.s.calls_answered_only
        for row in rows:
            status = str(row.get("call_status") or "").strip().lower()
            is_answered = status == ANSWERED
            answered += is_answered
            unanswered += status == UNANSWERED
            # CALLS_ANSWERED_ONLY (default off since 2026-12-03): every call status is listed; any call with a
            # playable recording link can be opened and audited, whatever its status.
            if answered_only and not is_answered:
                continue
            url = valid_recording_url(row.get("recording_url"))
            key = (int(row["id"]), row.get("dossier_code"))
            if url is None:
                if status != UNANSWERED:
                    continue  # an Answered row without a link, or a NULL-status row: nothing to show in either group
                ukey = (row.get("account_id"), str(row.get("call_start_date")), str(row.get("call_start_time")))
                if ukey in unrec:
                    if len(unrec[ukey]["keys"]) < MAX_COPIES:
                        unrec[ukey]["keys"].append(key)
                    continue
                fields = {c: (None if c in missing else to_json_value(row.get(c))) for c in CALL_COLUMNS}
                fields["recording_url"] = None  # the column holds placeholders such as "0" or "-"
                unrec[ukey] = {"keys": [key], "fields": fields, "category": UNANSWERED,
                               "key": "norec:" + "|".join(str(x) for x in ukey)}
                continue
            if url in by_url:
                if len(by_url[url]["keys"]) < MAX_COPIES:
                    by_url[url]["keys"].append(key)
                continue
            fields = {c: (None if c in missing else to_json_value(row.get(c))) for c in CALL_COLUMNS}
            fields["recording_url"] = url
            by_url[url] = {"keys": [key], "fields": fields, "category": ANSWERED if is_answered else UNANSWERED,
                           "key": url}

        def entry(rec: dict[str, Any], has_recording: bool) -> dict[str, Any]:
            f = rec["fields"]
            return {
                "call_ref": self.signer.sign({
                    "c": [list(k) for k in rec["keys"]],
                    # for the agent's APR row of that day
                    "emp": f.get("employee_code"),
                    "ag": f.get("connected_to_agent"),
                    "d": f.get("call_start_date"),
                    # what a call-quality audit records about the call (server-side facts, signed)
                    "acc": f.get("account_id"),
                    "camp": f.get("campaign_name"),
                    "url": f["recording_url"],
                    "t": f.get("call_start_time"),
                    "disp": f.get("disposition_name"),
                    "n": ref.get("n"),
                    **dict(zip(("pos", "tos"), _amounts_for(ref, f.get("account_id")), strict=True)),
                }, user.id, "call"),
                "key": rec["key"],  # stable id for the picker (call_refs are re-signed on every fetch)
                "copies": len(rec["keys"]), "category": rec["category"], "has_recording": has_recording, "fields": f,
            }

        recordings = [entry(rec, True) for rec in by_url.values()]
        unrecorded = [entry(rec, False) for rec in unrec.values()]
        return {
            "data_source": self.ds.name,
            "accounts": accounts,
            "period": period.as_json(),
            "summary": {
                "total_calls": len(rows), "answered": answered, "unanswered": unanswered,
                "recordings": len(recordings),
                # recordings per category, and every listed call per category (what the Answered / Unanswered
                # switch counts: recordings plus the unanswered calls without one)
                "recordings_by_category": {c: sum(r["category"] == c for r in recordings) for c in CATEGORIES},
                "calls_by_category": {c: sum(r["category"] == c for r in recordings + unrecorded) for c in CATEGORIES},
            },
            "answered_only": answered_only,
            "truncated": result.truncated,
            "fields": self.field_meta(missing),
            "recordings": recordings,
            # Unanswered calls without a recording (newest first): details only, nothing to play or audit
            "unrecorded": unrecorded,
        }

    # ------------------------------------------------------ agent performance --
    def agent_performance(self, user: User, call_ref: str) -> dict[str, Any]:
        """The APR row(s) of the agent who handled this call, for the call's date."""
        ref = self.signer.verify(call_ref, user.id, "call")
        # Unanswered calls carry "0" (or "-") in employee_code / connected_to_agent: no agent, not agent "0".
        emp = _agent_value(ref.get("emp"))
        name = _agent_value(ref.get("ag"))
        day = ref.get("d")
        base = {
            "data_source": self.ds.name, "agent_id": emp, "agent_name": name, "date": day,
            "source": f"{APR_TABLE} (agent_id = {CALL_TABLE}.employee_code, call_date = {CALL_TABLE}.call_start_date)",
            "fields": [{"key": f.column, "label": f.label, "type": f.type, "available": True,
                        "source": f"{APR_TABLE}.{f.column}"} for f in APR_FIELDS],
        }
        if not day or not (emp or name):
            return {**base, "status": "no_agent", "report": None, "other_sessions": []}
        try:
            d = date.fromisoformat(str(day)[:10])
        except ValueError:
            return {**base, "status": "no_agent", "report": None, "other_sessions": []}
        rows, matched_by, missing = self.ds.agent_performance(emp, name, d)
        base["fields"] = [{**f, "available": f["key"] not in missing} for f in base["fields"]]
        if not rows:
            # Say which days the APR uploads cover, so "no record" isn't mistaken for "agent didn't work".
            try:
                lo, hi = self.ds.apr_coverage()
            except Exception:  # noqa: BLE001 - coverage is a hint; never fail the request over it
                lo = hi = None
            coverage = {"from": lo.isoformat(), "to": hi.isoformat()} if lo and hi else None
            return {**base, "status": "not_found", "report": None, "other_sessions": [], "coverage": coverage}
        # Several rows for one agent-day: the dialer exports extra login sessions as separate rows with no
        # calls (often overlapping the main shift). Show the row with the calls; list the others, never sum.
        rows = sorted(rows, key=lambda r: (int(r.get("total_calls") or 0), int(r.get("answered_calls") or 0)), reverse=True)
        main, others = rows[0], rows[1:]
        return {
            **base,
            "status": "found",
            "matched_by": matched_by,
            # the exact rule that found this row (shown with "Show Data Source")
            "match_source": (
                f"{APR_TABLE}.agent_id = {CALL_TABLE}.employee_code" if matched_by == "agent_id"
                else f"{APR_TABLE}.agent_name = {CALL_TABLE}.connected_to_agent"
            ) + f" AND {APR_TABLE}.call_date = {CALL_TABLE}.call_start_date",
            "agent_id": main.get("agent_id") or emp,
            "agent_name": main.get("agent_name") or name,
            "upload_file": main.get("upload_file"),
            "report": {c: (None if c in missing else to_json_value(main.get(c))) for c in APR_COLUMNS},
            "other_sessions": [{c: to_json_value(r.get(c)) for c in APR_SESSION_COLUMNS} for r in others],
        }

    # ---------------------------------------------------------- transcript --
    def transcript(self, user: User, call_ref: str) -> tuple[dict[str, Any], int]:
        keys = [(int(cid), dc) for cid, dc in self.signer.verify(call_ref, user.id, "call")["c"]]
        call_id = keys[0][0]
        rec = self.ds.call_transcript(keys)
        text = (rec.transcription or "").strip() if rec else ""
        body = {
            "data_source": self.ds.name,
            "status": (rec.status if rec else None) or "none",
            "available": bool(text),
            "transcription": text or None,
            "final_disposition": rec.final_disposition if rec else None,
            "disposition_name": rec.disposition_name if rec else None,
            "reason": rec.reason if rec else None,
            "updated_at": to_json_value(rec.updated_at) if rec else None,
            "source": f"{TRANSCRIPT_TABLE}.transcription (cdr_case_id = {CALL_TABLE}.id)",
        }
        return body, call_id
