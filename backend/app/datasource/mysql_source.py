"""Live data source: the existing MySQL database, read through the verified schema mapping.

All identifiers come from SchemaMapping, which is checked against information_schema before the
first query. All values are bound parameters.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.config import Settings
from app.core.errors import ApiError
from app.datasource.base import (
    PK, CallList, ColumnDef, CustomerRecord, LoanRecord, SearchOutcome, SectionInfo, SectionPage, TranscriptRecord,
    to_json_value,
)
from app.datasource.calls_mysql import CallsRepo
from app.db.business import ReadOnlyDB, in_clause, quote_ident as q
from app.services.catalog import CUSTOMER_FIELDS, DEFAULT_SECTIONS, LOAN_FIELDS, SECTION_KINDS
from app.services.mapping import JoinedSource, SchemaMapping, SectionMap, validate_against_db
from app.services.normalize import NormalizedQuery

log = logging.getLogger(__name__)

_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="c360-q")

ROW_CAP = 200  # max lookup rows pulled per search (anti bulk extraction + performance)
SOURCE_ROW_CAP = 2000
MAX_PAGE = 100


class MySQLDataSource:
    name = "mysql"

    def __init__(self, settings: Settings, mapping: SchemaMapping) -> None:
        self.s = settings
        self.m = mapping
        self.db = ReadOnlyDB(settings)
        self._validated = False
        self._validation_error: str | None = None
        self._leading_index: set[tuple[str, str]] = set()
        self._vlock = threading.Lock()
        self._fresh_cache: tuple[float, dict[str, Any]] | None = None
        self._table_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        # Call Details doesn't depend on the schema mapping; it checks its own columns.
        self._calls = CallsRepo(lambda sql, params=None: self.db.select(sql, params), settings.db_name)

    # ----------------------------------------------------------- lifecycle --
    def start(self) -> None:
        self.db.start()
        try:
            self._ensure_validated()
        except ApiError:
            return  # logged; status endpoint reports it, queries are refused
        threading.Thread(target=self._preload_caches, name="c360-cache-preload", daemon=True).start()

    def _preload_caches(self) -> None:
        for js in [*self.m.customer.sources, *self.m.loan.sources]:
            if js.cache:
                try:
                    self._cached_table(js)
                except ApiError:
                    pass

    def stop(self) -> None:
        self.db.stop()

    @property
    def mapping_status(self) -> str:
        if self._validation_error:
            return "invalid"
        return self.m.status

    def _ensure_validated(self) -> None:
        if self._validated:
            return
        with self._vlock:
            if self._validated:
                return
            report = validate_against_db(self.m, self.db.select, self.s.db_name)
            if not report.ok:
                self._validation_error = "missing: " + ", ".join(report.missing)
                log.error("Schema mapping does not match the database. Missing %s", ", ".join(report.missing))
                raise ApiError(503, "mapping_invalid", "The data mapping is out of date with the database. Contact the administrator.")
            for item in report.unindexed:
                log.warning("Mapping column is not index-leading (possible full table scan): %s", item)
            self._leading_index = set(report.leading_index)
            self._validated = True
            self._validation_error = None
            log.info("Schema mapping validated against live database (status=%s)", self.m.status)

    # ------------------------------------------------------- lookup helpers --
    @property
    def _lt(self) -> str:
        return self.m.lookup.table

    @property
    def _pk(self) -> str:
        return self.m.lookup.primary_key

    def _lookup_columns(self) -> list[str]:
        cols = {self._pk}
        if self.m.customer.key:
            cols.add(self.m.customer.key)
        cols |= {f.column for f in self.m.customer.fields.values()}
        cols |= {f.column for f in self.m.loan.fields.values()}
        for js in [*self.m.customer.sources, *self.m.loan.sources]:
            cols |= {lcol for _, lcol in js.link.pairs}
        for s in self.m.sections:
            cols |= {lcol for _, lcol in s.link.pairs}
        return self._physical(cols)

    def _physical(self, cols: set[str]) -> list[str]:
        """Replace derived (virtual) lookup columns by the real columns they're computed from."""
        out: set[str] = set()
        for c in cols:
            out |= self.m.lookup.physical(c)
        return sorted(out)

    def _fetch_lookup(self, column: str, values: list[Any], limit: int) -> list[dict[str, Any]]:
        values = [v for v in dict.fromkeys(values) if v is not None]
        if not values:
            return []
        clause, params = in_clause("v", values)
        sql = (
            f"SELECT {', '.join(q(c) for c in self._lookup_columns())} FROM {q(self._lt)} "
            f"WHERE {q(column)} IN {clause} ORDER BY {q(self._pk)} DESC LIMIT {int(limit)}"
        )
        rows = self.db.select(sql, params)
        self.m.lookup.derive(rows)
        return rows

    # -------------------------------------------------------------- search --
    def search(self, nq: NormalizedQuery, max_customers: int) -> SearchOutcome:
        sources = self.m.lookup.phone if nq.type == "phone" else self.m.lookup.loan_account
        if not sources:
            what = "phone number" if nq.type == "phone" else "loan account number"
            raise ApiError(503, "search_not_configured",
                           f"Search by {what} is not configured yet (schema mapping pending verification).")
        self._ensure_validated()
        rows: dict[PK, dict[str, Any]] = {}
        truncated = False

        def run(src) -> tuple[list[dict[str, Any]], bool]:  # noqa: ANN001
            trunc = False
            if src.table is None:
                found = self._fetch_lookup(src.column, list(nq.variants), ROW_CAP + 1)
            else:
                clause, params = in_clause("v", list(nq.variants))
                keys = self.db.select(
                    f"SELECT DISTINCT {q(src.link.column)} AS k FROM {q(src.table)} "
                    f"WHERE {q(src.column)} IN {clause} LIMIT {ROW_CAP + 1}",
                    params,
                )
                trunc = len(keys) > ROW_CAP
                found = self._fetch_lookup(src.link.lookup_column, [k["k"] for k in keys], ROW_CAP + 1)
            return found, trunc or len(found) > ROW_CAP

        # Sources are independent: run them concurrently (each DB round trip is slow over the tunnel).
        results = list(_POOL.map(run, sources)) if len(sources) > 1 else [run(sources[0])]
        for found, trunc in results:
            truncated |= trunc
            for r in found[:ROW_CAP]:
                rows[r[self._pk]] = r

        key = self.m.customer.key
        if key and self.m.customer.expand and rows:
            expanded = self._fetch_lookup(key, [r[key] for r in rows.values()], ROW_CAP + 1)
            truncated |= len(expanded) > ROW_CAP
            for r in expanded[:ROW_CAP]:
                rows[r[self._pk]] = r

        groups = self._group(list(rows.values()))
        if len(groups) > max_customers:
            truncated = True
            groups = groups[:max_customers]
        customers = [self._build_customer(rows, g, light=True) for g in groups]
        return SearchOutcome(customers=customers, truncated=truncated)

    def _loan_key(self, row: dict[str, Any]) -> Any:
        f = self.m.loan.fields.get(self.m.loan.dedupe_by or "")
        val = row.get(f.column) if f else None
        return ("loan", str(val).strip().upper()) if val not in (None, "") else ("pk", row[self._pk])

    def _customer_key(self, row: dict[str, Any]) -> Any:
        if self.m.customer.key and row.get(self.m.customer.key) not in (None, ""):
            return ("key", row[self.m.customer.key])
        name = self.m.customer.fields.get("name")
        if name and row.get(name.column):
            return ("name", str(row[name.column]).strip().lower())
        return ("all",)

    def _group(self, rows: list[dict[str, Any]]) -> list[list[list[PK]]]:
        """→ customers, each a list of loans, each a list of pks (newest first)."""
        rows = sorted(rows, key=lambda r: r[self._pk], reverse=True)
        customers: dict[Any, dict[Any, list[PK]]] = {}
        for r in rows:
            customers.setdefault(self._customer_key(r), {}).setdefault(self._loan_key(r), []).append(r[self._pk])
        return [list(loans.values()) for loans in customers.values()]

    def _build_customer(
        self, rows_by_pk: dict[PK, dict[str, Any]], loan_groups: list[list[PK]], light: bool = False
    ) -> CustomerRecord:
        """light=True (search results): only in-memory cached sources, no extra DB round trips."""
        loans: list[LoanRecord] = []
        all_rows: list[dict[str, Any]] = []
        for pks in loan_groups:
            lrows = [rows_by_pk[p] for p in pks if p in rows_by_pk]
            if not lrows:
                continue
            all_rows += lrows
            fields, srcs = self._merge(lrows, self.m.loan.fields)
            loans.append(LoanRecord(pks=[r[self._pk] for r in lrows], fields=fields, sources=srcs))
        all_rows.sort(key=lambda r: r[self._pk], reverse=True)
        cfields, csrcs = self._merge(all_rows, self.m.customer.fields)
        customer = CustomerRecord(fields=cfields, loans=loans, sources=csrcs)
        sources = [js for js in self.m.loan.sources if js.cache or not light]
        # every row of a loan (newest first): a re-allocated loan has history under older batch codes too
        self._apply_sources(
            sources, [(l.fields, l.sources, rows_by_pk[p]) for l in loans for p in l.pks if p in rows_by_pk]
        )
        if all_rows and not light:
            self._apply_sources(self.m.customer.sources, [(customer.fields, customer.sources, all_rows[0])])
        return customer

    def _merge(self, rows: list[dict[str, Any]], fields: dict) -> tuple[dict[str, Any], dict[str, str]]:
        """Newest non-empty value per logical field, plus the "table.column" each value came from."""
        out: dict[str, Any] = {}
        src: dict[str, str] = {}
        for logical, spec in fields.items():
            out[logical] = None
            for r in rows:
                if r.get(spec.column) not in (None, ""):
                    out[logical] = r[spec.column]
                    src[logical] = f"{self._lt}.{self.m.lookup.source_of(r, spec.column)}"
                    break
        return out, src

    @staticmethod
    def _key_of(row: dict[str, Any], cols: list[str]) -> tuple | None:
        k = tuple(row.get(c) for c in cols)
        return None if any(v is None for v in k) else k

    def _link_where(self, pairs: list[tuple[str, str]], keys: list[tuple], prefix: str) -> tuple[str, dict[str, Any]]:
        """`col IN (...)` for single-column links, `(a=:x AND b=:y) OR ...` for composite ones."""
        if len(pairs) == 1:
            clause, params = in_clause(prefix, [k[0] for k in keys])
            return f"{q(pairs[0][0])} IN {clause}", params
        params: dict[str, Any] = {}
        ors = []
        for i, key in enumerate(keys):
            ands = []
            for j, (col, _) in enumerate(pairs):
                params[f"{prefix}{i}_{j}"] = key[j]
                ands.append(f"{q(col)} = :{prefix}{i}_{j}")
            ors.append("(" + " AND ".join(ands) + ")")
        return "(" + " OR ".join(ors) + ")", params

    def _cached_table(self, js: JoinedSource) -> list[dict[str, Any]]:
        now = time.time()
        hit = self._table_cache.get(js.table + "|" + js.model_dump_json())
        if hit and now - hit[0] < 600:
            return hit[1]
        cols = [c for c, _ in js.link.pairs]
        sel = [f"{q(c)} AS `__k{i}`" for i, c in enumerate(cols)] + [f"{q(f.column)} AS {q(k)}" for k, f in js.fields.items()]
        order = f" ORDER BY {q(js.order_by.column)} {js.order_by.dir.upper()}" if js.order_by else ""
        rows = self.db.select(f"SELECT {', '.join(sel)} FROM {q(js.table)}{order} LIMIT 5001")
        if len(rows) > 5000:
            log.warning("Cached source %s exceeds 5000 rows; set cache: false", js.table)
        self._table_cache[js.table + "|" + js.model_dump_json()] = (now, rows)
        return rows

    def _apply_sources(self, sources: list[JoinedSource], targets: list[tuple[dict, dict, dict]]) -> None:
        """targets: (fields to fill, field→source map to update, lookup row providing the link values)."""
        for js in sources:
            if not js.fields:
                continue
            lcols = [lc for _, lc in js.link.pairs]
            keys = [k for k in dict.fromkeys(self._key_of(row, lcols) for _, _, row in targets) if k is not None]
            if not keys:
                continue
            if js.cache:
                found = self._cached_table(js)
            else:
                where, params = self._link_where(js.link.pairs, keys, "v")
                sel = [f"{q(c)} AS `__k{i}`" for i, (c, _) in enumerate(js.link.pairs)]
                sel += [f"{q(f.column)} AS {q(k)}" for k, f in js.fields.items()]
                order = f" ORDER BY {q(js.order_by.column)} {js.order_by.dir.upper()}" if js.order_by else ""
                found = self.db.select(
                    f"SELECT {', '.join(sel)} FROM {q(js.table)} WHERE {where}{order} LIMIT {SOURCE_ROW_CAP}", params
                )
            # rows arrive in order_by order: take each field's first non-empty value per key
            best: dict[tuple, dict[str, Any]] = {}
            for r in found:
                acc = best.setdefault(tuple(r[f"__k{i}"] for i in range(len(lcols))), {})
                for k in js.fields:
                    if acc.get(k) in (None, "") and r.get(k) not in (None, ""):
                        acc[k] = r[k]
            for target, srcmap, row in targets:
                hit = best.get(self._key_of(row, lcols))  # type: ignore[arg-type]
                if hit:
                    for k in js.fields:
                        if target.get(k) in (None, "") and hit.get(k) not in (None, ""):
                            target[k] = hit[k]
                            srcmap[k] = f"{js.table}.{js.fields[k].column}"

    # ------------------------------------------------------------ customer --
    def load_customer(self, loan_groups: list[list[PK]]) -> CustomerRecord | None:
        self._ensure_validated()
        pks = [p for g in loan_groups for p in g]
        rows = self._fetch_lookup(self._pk, pks, len(pks) + 1)
        if not rows:
            return None
        return self._build_customer({r[self._pk]: r for r in rows}, loan_groups)

    # ------------------------------------------------------------ sections --
    def _section(self, key: str) -> SectionMap | None:
        return next((s for s in self.m.sections if s.key == key), None)

    def sections(self) -> list[SectionInfo]:
        out: list[SectionInfo] = []
        mapped = {s.key: s for s in self.m.sections}
        for s in self.m.sections:
            kind = SECTION_KINDS[s.kind]
            cols = [
                ColumnDef(
                    key=k,
                    label=f.label or (kind.fields[k].label if k in kind.fields else k.replace("_", " ").title()),
                    type=f.type or (kind.fields[k].type if k in kind.fields else "text"),
                    pii=f.pii or (kind.fields[k].pii if k in kind.fields else None),
                    sortable=k in s.sortable,
                    filterable=k in s.filterable,
                    source=f"{s.table}.{f.column}",
                )
                for k, f in s.fields.items()
            ]
            if s.effective_scope == "loan" and "loan_account_number" in self.m.loan.fields:
                lc = self.m.loan.fields["loan_account_number"].column
                lsrc = self.m.lookup.derived[lc].describe() if lc in self.m.lookup.derived else lc
                cols.insert(0, ColumnDef("loan_account_number", "Loan Account No.", "text", source=f"{self._lt}.{lsrc}"))
            out.append(SectionInfo(s.key, s.kind, s.effective_title, s.effective_scope, True, cols))
        for k in DEFAULT_SECTIONS:  # declared-but-unavailable sections, so the UI can say so
            if k not in mapped and not any(s.kind == k for s in self.m.sections):
                kd = SECTION_KINDS[k]
                out.append(SectionInfo(k, k, kd.title, kd.scope, False))
        return out

    def section_rows(
        self, key: str, loan_groups: list[list[PK]], *, page: int, page_size: int,
        sort: str | None, direction: str, filter_field: str | None, filter_value: str | None,
    ) -> SectionPage:
        s = self._section(key)
        if s is None:
            raise ApiError(404, "not_found", "This section is not available.")
        if page > MAX_PAGE:
            raise ApiError(400, "invalid_query", f"Paging is limited to {MAX_PAGE} pages. Use filters to narrow results.")
        self._ensure_validated()
        pks = [p for g in loan_groups for p in g]
        loan_col = self.m.loan.fields.get("loan_account_number")
        lcols = [lc for _, lc in s.link.pairs]
        cols = {self._pk, *lcols} | ({loan_col.column} if loan_col else set())
        clause, params = in_clause("p", pks)
        lrows = self.db.select(
            f"SELECT {', '.join(q(c) for c in self._physical(cols))} FROM {q(self._lt)} WHERE {q(self._pk)} IN {clause}",
            params,
        )
        self.m.lookup.derive(lrows)
        link_to_loan: dict[tuple, Any] = {}
        for r in lrows:
            k = self._key_of(r, lcols)
            if k is not None:
                link_to_loan[k] = r.get(loan_col.column) if loan_col else None
        if not link_to_loan:
            return SectionPage(rows=[], has_more=False)

        link_sql, params = self._link_where(s.link.pairs, list(link_to_loan), "l")
        where = [link_sql]
        if filter_field:
            if filter_field not in s.filterable:
                raise ApiError(400, "invalid_query", "That column can't be filtered.", field="filter_field")
            where.append(f"{q(s.fields[filter_field].column)} = :fv")
            params["fv"] = filter_value
        if sort:
            if sort not in s.sortable:
                raise ApiError(400, "invalid_query", "That column can't be sorted.", field="sort")
            order = f" ORDER BY {q(s.fields[sort].column)} {'ASC' if direction == 'asc' else 'DESC'}"
        elif s.order_by:
            order = f" ORDER BY {q(s.order_by.column)} {s.order_by.dir.upper()}"
        else:
            order = ""
        sel = [f"{q(c)} AS `__l{i}`" for i, (c, _) in enumerate(s.link.pairs)]
        sel += [f"{q(f.column)} AS {q(k)}" for k, f in s.fields.items()]
        sql = (
            f"SELECT {', '.join(sel)} FROM {q(s.table)} WHERE {' AND '.join(where)}{order} "
            f"LIMIT {int(page_size) + 1} OFFSET {int((page - 1) * page_size)}"
        )
        found = self.db.select(sql, params)
        has_more = len(found) > page_size
        out = []
        for r in found[:page_size]:
            link = tuple(r.pop(f"__l{i}", None) for i in range(len(s.link.pairs)))
            row = {k: to_json_value(v) for k, v in r.items()}
            if s.effective_scope == "loan" and loan_col:
                row["loan_account_number"] = to_json_value(link_to_loan.get(link))
            out.append(row)
        return SectionPage(rows=out, has_more=has_more)

    # -------------------------------------------------------- call details --
    def account_has_calls(self, account: str) -> bool:
        return self._calls.account_has_calls(account)

    def calls(self, accounts: list[str], date_from, date_to, limit: int) -> CallList:  # noqa: ANN001
        return self._calls.calls(accounts, date_from, date_to, limit)

    def call_transcript(self, calls: list[tuple[int, str | None]]) -> TranscriptRecord | None:
        return self._calls.call_transcript(calls)

    def agent_performance(self, agent_id, agent_name, day):  # noqa: ANN001, ANN201
        return self._calls.agent_performance(agent_id, agent_name, day)

    def apr_coverage(self):  # noqa: ANN201
        return self._calls.apr_coverage()

    def final_dispositions(self, calls):  # noqa: ANN001, ANN201
        return self._calls.final_dispositions(calls)

    # ------------------------------------------------------------- status --
    def freshness(self) -> dict[str, Any]:
        now = time.time()
        if self._fresh_cache and now - self._fresh_cache[0] < 300:
            return self._fresh_cache[1]
        f = self.m.freshness
        result: dict[str, Any] = {"last_updated": None, "source": None}
        if f:
            try:
                if f.column and (f.table, f.column) in self._leading_index:
                    v = self.db.select(f"SELECT MAX({q(f.column)}) AS m FROM {q(f.table)}")[0]["m"]
                    result = {"last_updated": to_json_value(v), "source": "column"}
                else:
                    r = self.db.select(
                        "SELECT UPDATE_TIME AS u FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = :db AND TABLE_NAME = :t",
                        {"db": self.s.db_name, "t": f.table},
                    )
                    if r and r[0]["u"]:
                        result = {"last_updated": to_json_value(r[0]["u"]), "source": "table_stats"}
            except ApiError:
                pass
        self._fresh_cache = (now, result)
        return result

    def status(self) -> dict[str, Any]:
        t = self.db.tunnel
        tunnel = (
            {"state": t.status.state, "since": t.status.since.isoformat() if t.status.since else None,
             "reconnects": t.status.reconnects}
            if t else {"state": "disabled", "since": None, "reconnects": 0}
        )
        ok, latency = self.db.ping()
        return {
            "tunnel": tunnel,
            "database": {"reachable": ok, "latency_ms": latency, "server_version": self.db.server_version},
        }
