"""Read-only queries for Call Details: cdr_outcomes (calls, recordings) and transcriptions.

Column names are checked against information_schema once (cached) before any query, so a column
that one server lacks is skipped and reported instead of breaking the request. Every value is a
bound parameter; identifiers come only from the fixed catalog in app.services.calls.

Index use (verified on both live servers, 2026-11-28):
  cdr_outcomes   idx_cdr_account_dossier_id (account_id, dossier_code, id): account lookup
  transcriptions uq_transcriptions_dossier_case_entity (dossier_code, cdr_case_id, entity): transcript
                 lookup. transcriptions.dossier_code equalled the call's dossier_code in 589/589
                 sampled rows; cdr_case_id alone is indexed on only one of the two servers.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date
from typing import Any, Callable

from app.core.errors import ApiError
from app.datasource.base import CallList, TranscriptRecord
from app.db.business import in_clause, quote_ident as q
from app.services.calls import (
    APR_COLUMNS, APR_TABLE, CALL_COLUMNS, CALL_TABLE, DATE_FILTER_COLUMN, REQUIRED_CALL_COLUMNS, TRANSCRIPT_TABLE,
)

log = logging.getLogger(__name__)

SelectFn = Callable[..., list[dict[str, Any]]]

TRANSCRIPT_COLUMNS = ("id", "cdr_case_id", "entity", "status", "transcription", "final_disposition",
                      "disposition_name", "reason", "updated_at")
REQUIRED_TRANSCRIPT_COLUMNS = ("id", "cdr_case_id", "status", "transcription")
APR_UPLOADS_TABLE = "apr_uploads"
REQUIRED_APR_COLUMNS = ("id", "agent_id", "agent_name", "call_date")
SCHEMA_TTL_S = 600


def _as_date(v: Any) -> date | None:
    """MySQL returns DATE as date; SQLite (tests) as 'YYYY-MM-DD' text."""
    if v is None or isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


class CallsRepo:
    def __init__(self, select: SelectFn, db_name: str) -> None:
        self._select = select
        self._db_name = db_name
        self._lock = threading.Lock()
        self._schema: tuple[float, dict[str, set[str]]] | None = None
        self.case_id_indexed = True  # transcriptions.cdr_case_id leads an index (refreshed with the schema)
        self._apr_cov: tuple[float, tuple[date | None, date | None]] | None = None

    # -------------------------------------------------------------- schema --
    def columns(self) -> dict[str, set[str]]:
        now = time.time()
        if self._schema and now - self._schema[0] < SCHEMA_TTL_S:
            return self._schema[1]
        with self._lock:
            if self._schema and now - self._schema[0] < SCHEMA_TTL_S:
                return self._schema[1]
            rows = self._select(
                "SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = :db AND TABLE_NAME IN (:t1, :t2, :t3, :t4)",
                {"db": self._db_name, "t1": CALL_TABLE, "t2": TRANSCRIPT_TABLE, "t3": APR_TABLE, "t4": APR_UPLOADS_TABLE},
            )
            have: dict[str, set[str]] = {CALL_TABLE: set(), TRANSCRIPT_TABLE: set(), APR_TABLE: set(), APR_UPLOADS_TABLE: set()}
            for r in rows:
                have.setdefault(r["t"], set()).add(r["c"])
            self._check_indexes()
            missing = [c for c in CALL_COLUMNS if c not in have[CALL_TABLE]]
            if missing:
                log.info("Call Details: %s lacks column(s) %s; shown as unavailable", CALL_TABLE, ", ".join(missing))
            self._schema = (now, have)
            return have

    def _check_indexes(self) -> None:
        rows = self._select(
            "SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = :db AND SEQ_IN_INDEX = 1 AND "
            "((TABLE_NAME = :t1 AND COLUMN_NAME = 'account_id') OR (TABLE_NAME = :t2 AND COLUMN_NAME = 'cdr_case_id'))",
            {"db": self._db_name, "t1": CALL_TABLE, "t2": TRANSCRIPT_TABLE},
        )
        leading = {(r["t"], r["c"]) for r in rows}
        if (CALL_TABLE, "account_id") not in leading:
            log.warning("Call Details: %s.account_id is not index-leading; lookups may be slow", CALL_TABLE)
        # Not a problem by itself: lookups go through (dossier_code, cdr_case_id, entity) first.
        self.case_id_indexed = (TRANSCRIPT_TABLE, "cdr_case_id") in leading

    def _call_columns(self) -> tuple[list[str], list[str]]:
        have = self.columns()[CALL_TABLE]
        absent = [c for c in REQUIRED_CALL_COLUMNS if c not in have] + ([] if "id" in have else ["id"])
        if absent:
            log.error("Call Details unavailable: %s lacks %s", CALL_TABLE, ", ".join(absent))
            raise ApiError(503, "calls_not_configured",
                           "Call details are not available in the connected database. Contact the administrator.")
        return [c for c in CALL_COLUMNS if c in have], [c for c in CALL_COLUMNS if c not in have]

    # ------------------------------------------------------------- queries --
    def account_has_calls(self, account: str) -> bool:
        self._call_columns()
        rows = self._select(f"SELECT 1 AS x FROM {q(CALL_TABLE)} WHERE {q('account_id')} = :a LIMIT 1", {"a": account})
        return bool(rows)

    def calls(self, accounts: list[str], date_from: date | None, date_to: date | None, limit: int) -> CallList:
        """Calls for the accounts made (cdr_outcomes.call_start_date, a DATE) within [date_from, date_to], inclusive.

        The account index (idx_cdr_account_dossier_id) narrows to the account's rows (~100), and the date is
        checked on those: verified on live data 2026-12-02, one round trip. Newest call first; among copies of
        the same call (re-uploads), the newest upload first, so its details are the ones shown.
        """
        present, missing = self._call_columns()
        if not accounts:
            return CallList(rows=[], missing_columns=missing, truncated=False)
        clause, params = in_clause("a", accounts)
        where = [f"{q('account_id')} IN {clause}"]
        if date_from and date_to:
            where.append(f"{q(DATE_FILTER_COLUMN)} >= :df AND {q(DATE_FILTER_COLUMN)} <= :dt")
            params.update(df=date_from, dt=date_to)
        order = [f"{q(DATE_FILTER_COLUMN)} DESC"]
        order += [f"{q(c)} DESC" for c in ("call_start_time", "created_at") if c in present]
        order.append(f"{q('id')} DESC")
        # dossier_code isn't displayed, but it makes the transcript lookup index-friendly.
        extra = ["dossier_code"] if "dossier_code" in self.columns()[CALL_TABLE] else []
        cols = ", ".join(q(c) for c in dict.fromkeys(["id", *extra, *present]))
        rows = self._select(
            f"SELECT {cols} FROM {q(CALL_TABLE)} WHERE {' AND '.join(where)} "
            f"ORDER BY {', '.join(order)} LIMIT {int(limit) + 1}",
            params,
        )
        return CallList(rows=rows[:limit], missing_columns=missing, truncated=len(rows) > limit)

    def call_transcript(self, calls: list[tuple[int, str | None]]) -> TranscriptRecord | None:
        """Transcript for a call, given (cdr_outcomes.id, cdr_outcomes.dossier_code) of the call and of any
        duplicate rows of the same recording. transcriptions.cdr_case_id = cdr_outcomes.id."""
        have = self.columns()[TRANSCRIPT_TABLE]
        absent = [c for c in REQUIRED_TRANSCRIPT_COLUMNS if c not in have]
        if absent:
            log.error("Transcripts unavailable: %s lacks %s", TRANSCRIPT_TABLE, ", ".join(absent))
            raise ApiError(503, "transcripts_not_configured",
                           "Transcripts are not available in the connected database. Contact the administrator.")
        if not calls:
            return None
        cols = [c for c in TRANSCRIPT_COLUMNS if c in have]
        params: dict[str, Any] = {}
        entity = ""
        if "entity" in have:
            entity = f" AND {q('entity')} = :ent"
            params["ent"] = "CDR"
        # cdr_case_id is VARCHAR: bind strings so the index is used (a numeric bind forces a scan).
        keyed = [(str(int(cid)), dc) for cid, dc in calls]
        with_dc = [(cid, dc) for cid, dc in keyed if dc not in (None, "")] if "dossier_code" in have else []
        rows: list[dict[str, Any]] = []
        if with_dc:
            ors = []
            for i, (cid, dc) in enumerate(with_dc):
                params[f"d{i}"], params[f"c{i}"] = dc, cid
                ors.append(f"({q('dossier_code')} = :d{i} AND {q('cdr_case_id')} = :c{i})")
            rows = self._select(
                f"SELECT {', '.join(q(c) for c in cols)} FROM {q(TRANSCRIPT_TABLE)} "
                f"WHERE ({' OR '.join(ors)}){entity} ORDER BY {q('id')} DESC LIMIT 20",
                params,
            )
        if not rows and (len(with_dc) < len(keyed) or self.case_id_indexed):
            # No dossier_code to narrow by, or (where cdr_case_id is indexed) a row filed under another code.
            clause, cparams = in_clause("c", [cid for cid, _ in keyed])
            rows = self._select(
                f"SELECT {', '.join(q(c) for c in cols)} FROM {q(TRANSCRIPT_TABLE)} "
                f"WHERE {q('cdr_case_id')} IN {clause}{entity} ORDER BY {q('id')} DESC LIMIT 20",
                {**cparams, **({"ent": "CDR"} if entity else {})},
            )
        if not rows:
            return None
        # Prefer the newest row that actually has text; otherwise report the newest row's status.
        best = next((r for r in rows if (r.get("transcription") or "").strip()), rows[0])
        return TranscriptRecord(
            status=best.get("status"),
            transcription=best.get("transcription"),
            final_disposition=best.get("final_disposition"),
            disposition_name=best.get("disposition_name"),
            reason=best.get("reason"),
            updated_at=best.get("updated_at"),
        )

    def final_dispositions(self, calls: list[tuple[int, str | None]]) -> dict[int, str]:
        """cdr_outcomes.id → the newest non-empty transcriptions.final_disposition (entity 'CDR') for that call.

        For the audit export: one query per 500 calls. Where transcriptions.cdr_case_id leads an index (it does
        on the production server), the ids are looked up directly; otherwise via (dossier_code, cdr_case_id).
        """
        have = self.columns()[TRANSCRIPT_TABLE]
        if not {"id", "cdr_case_id", "final_disposition"} <= have or not calls:
            return {}
        entity = f" AND {q('entity')} = :ent" if "entity" in have else ""
        base = {"ent": "CDR"} if entity else {}
        keyed = list(dict.fromkeys((str(int(cid)), dc) for cid, dc in calls))
        out: dict[int, str] = {}
        sql = (f"SELECT {q('cdr_case_id')} AS c, {q('final_disposition')} AS f FROM {q(TRANSCRIPT_TABLE)} "
               "WHERE {where}" + entity +
               f" AND {q('final_disposition')} IS NOT NULL AND {q('final_disposition')} <> '' ORDER BY {q('id')} DESC")
        if self.case_id_indexed or "dossier_code" not in have:
            ids = list(dict.fromkeys(cid for cid, _ in keyed))
            for i in range(0, len(ids), 500):
                clause, params = in_clause("c", ids[i:i + 500])
                for r in self._select(sql.format(where=f"{q('cdr_case_id')} IN {clause}"), {**params, **base}):
                    out.setdefault(int(r["c"]), r["f"])
        else:
            pairs = [(cid, dc) for cid, dc in keyed if dc not in (None, "")]
            for i in range(0, len(pairs), 200):
                params: dict[str, Any] = dict(base)
                ors = []
                for j, (cid, dc) in enumerate(pairs[i:i + 200]):
                    params[f"d{j}"], params[f"c{j}"] = dc, cid
                    ors.append(f"({q('dossier_code')} = :d{j} AND {q('cdr_case_id')} = :c{j})")
                for r in self._select(sql.format(where=f"({' OR '.join(ors)})"), params):
                    out.setdefault(int(r["c"]), r["f"])
        return out

    def apr_coverage(self) -> tuple[date | None, date | None]:
        """MIN/MAX(apr_records.call_date): answered from idx_apr_call_date in one round trip, cached for SCHEMA_TTL_S
        (APR files are uploaded about once a day)."""
        now = time.time()
        cached = self._apr_cov
        if cached and now - cached[0] < SCHEMA_TTL_S:
            return cached[1]
        if "call_date" not in self.columns()[APR_TABLE]:
            return None, None
        rows = self._select(f"SELECT MIN(`call_date`) AS lo, MAX(`call_date`) AS hi FROM {q(APR_TABLE)}")
        lo, hi = (rows[0]["lo"], rows[0]["hi"]) if rows else (None, None)
        cov = (_as_date(lo), _as_date(hi))
        self._apr_cov = (now, cov)
        return cov

    def agent_performance(
        self, agent_id: str | None, agent_name: str | None, day: date
    ) -> tuple[list[dict[str, Any]], str | None, list[str]]:
        """APR rows for one agent-day: (rows, matched_by "agent_id"|"agent_name", missing APR columns).

        apr_records.agent_id = cdr_outcomes.employee_code; agent_name is the fallback (verified 150/150
        names on 2026-11-25). idx_apr_call_date keeps this to one day's rows (~200).
        """
        cols = self.columns()
        have = cols[APR_TABLE]
        if any(c not in have for c in REQUIRED_APR_COLUMNS):
            log.error("Agent performance unavailable: %s missing or incomplete", APR_TABLE)
            raise ApiError(503, "apr_not_configured",
                           "Agent performance (APR) is not available in the connected database.")
        present = [c for c in APR_COLUMNS if c in have]
        missing = [c for c in APR_COLUMNS if c not in have]
        ors, params = [], {"d": day}
        if agent_id:
            ors.append("a.`agent_id` = :emp")
            params["emp"] = agent_id
        if agent_name:
            ors.append("a.`agent_name` = :name")
            params["name"] = agent_name
        if not ors:
            return [], None, missing
        sel = ["a.`id`", "a.`agent_id`", "a.`agent_name`", *(f"a.{q(c)}" for c in present)]
        join = ""
        if {"id", "file_name"} <= cols[APR_UPLOADS_TABLE] and "apr_upload_id" in have:
            sel.append("u.`file_name` AS `upload_file`")
            join = f" LEFT JOIN {q(APR_UPLOADS_TABLE)} u ON u.`id` = a.`apr_upload_id`"
        rows = self._select(
            f"SELECT {', '.join(sel)} FROM {q(APR_TABLE)} a{join} "
            f"WHERE a.`call_date` = :d AND ({' OR '.join(ors)}) ORDER BY a.`id` LIMIT 20",
            params,
        )
        by_id = [r for r in rows if agent_id and str(r.get("agent_id") or "").strip().upper() == agent_id.upper()]
        if by_id:
            return by_id, "agent_id", missing
        return rows, ("agent_name" if rows else None), missing
