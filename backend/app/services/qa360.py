"""Business orchestration: search → grouped customers → overview → sections, with masking + refs."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import RefSigner
from app.datasource.base import PK, CustomerRecord, DataSource, LoanRecord, SectionInfo, money_str, to_json_value
from app.db.appdb import User
from app.services.calls import sign_calls_ref
from app.services.catalog import CUSTOMER_FIELDS, LOAN_FIELDS
from app.services.masking import mask_value
from app.services.normalize import NormalizedQuery

MAX_LOANS_PER_REF = 60


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except (InvalidOperation, ValueError):
        return None


def _amounts(loan_fields: list[dict[str, Any]]) -> dict[str, tuple[Any, Any]]:
    """Loan account number → (POS, TOS) for the call audit: POS = dossier.portfolio_outstanding (outstanding_balance),
    TOS = dossier.loan_amount (sanctioned_amount), per config/schema_mapping.yaml."""
    out: dict[str, tuple[Any, Any]] = {}
    for lf in loan_fields:
        acct = lf.get("loan_account_number")
        if acct not in (None, "") and str(acct).strip().upper() not in out:
            out[str(acct).strip().upper()] = (lf.get("outstanding_balance"), lf.get("sanctioned_amount"))
    return out


class QA360Service:
    def __init__(self, ds: DataSource, signer: RefSigner, settings: Settings) -> None:
        self.ds = ds
        self.signer = signer
        self.s = settings

    # -------------------------------------------------------------- helpers --
    @staticmethod
    def _can_pii(user: User) -> bool:
        from app.core.security import permissions_for
        return "view_pii" in permissions_for(user.role)

    def _customer_fields(self, rec: CustomerRecord, pii: bool) -> dict[str, Any]:
        out = {}
        for k in CUSTOMER_FIELDS:
            v = to_json_value(rec.fields.get(k))
            out[k] = mask_value(v, CUSTOMER_FIELDS[k].pii, pii)
        return out

    @staticmethod
    def _loan_fields(loan: LoanRecord) -> dict[str, Any]:
        out = {}
        for k, fd in LOAN_FIELDS.items():
            v = loan.fields.get(k)
            if fd.type == "money":
                out[k] = money_str(v)
            elif fd.type == "number" and v not in (None, ""):
                try:
                    out[k] = int(v)
                except (TypeError, ValueError):
                    out[k] = to_json_value(v)
            else:
                out[k] = to_json_value(v)
        return out

    def _loan_ref(self, user: User, loan: LoanRecord) -> str:
        return self.signer.sign({"l": loan.pks}, user.id, "loan")

    def _customer_ref(self, user: User, rec: CustomerRecord) -> str:
        return self.signer.sign({"l": [l.pks for l in rec.loans[:MAX_LOANS_PER_REF]]}, user.id, "customer")

    def resolve_customer_ref(self, user: User, ref: str) -> list[list[PK]]:
        return self.signer.verify(ref, user.id, "customer")["l"]

    def resolve_loan_ref(self, user: User, loan_ref: str, customer_groups: list[list[PK]]) -> list[list[PK]]:
        pks = self.signer.verify(loan_ref, user.id, "loan")["l"]
        allowed = {p for g in customer_groups for p in g}
        if not set(pks) <= allowed:
            raise ApiError(404, "not_found", "This loan does not belong to the selected customer.")
        return [pks]

    # --------------------------------------------------------------- search --
    def search(self, user: User, nq: NormalizedQuery) -> dict[str, Any]:
        outcome = self.ds.search(nq, self.s.max_search_results)
        pii = self._can_pii(user)
        results = []
        for rec in outcome.customers:
            if not rec.loans:
                continue
            cf = self._customer_fields(rec, pii)
            results.append({
                "ref": self._customer_ref(user, rec),
                "customer": {k: cf.get(k) for k in ("customer_id", "name", "mobile", "status")},
                "loans": [
                    {"loan_ref": self._loan_ref(user, l),
                     **{k: lf[k] for k in ("loan_account_number", "product", "lender", "loan_status", "dpd",
                                            "outstanding_balance")}}
                    for l in rec.loans
                    for lf in [self._loan_fields(l)]
                ],
            })
        return {"results": results, "truncated": outcome.truncated}

    # ------------------------------------------------------------- overview --
    def overview(self, user: User, ref: str) -> tuple[dict[str, Any], list[list[PK]]]:
        groups = self.resolve_customer_ref(user, ref)
        rec = self.ds.load_customer(groups)
        if rec is None:
            raise ApiError(404, "not_found", "This customer record is no longer available. Please search again.")
        pii = self._can_pii(user)
        cust_fields = self._customer_fields(rec, pii)
        cust_name = cust_fields.get("name")  # as this user may see it
        loans = []
        for l in rec.loans:
            lf = self._loan_fields(l)
            loans.append({
                "loan_ref": self._loan_ref(user, l), "fields": lf,
                "sources": {k: v for k, v in l.sources.items() if k in LOAN_FIELDS},
                # Call Details: cdr_outcomes.account_id = this loan's account number
                "calls_ref": sign_calls_ref(self.signer, user.id, [lf.get("loan_account_number")], cust_name,
                                            _amounts([lf])),
            })

        def formula(fn: str, key: str) -> str | None:
            """e.g. "SUM(dossier.portfolio_outstanding)", built from where the values actually came from."""
            cols = sorted({l["sources"][key] for l in loans if key in l["sources"]})
            return f"{fn}({' + '.join(cols)})" if cols else None

        def total(key: str) -> str | None:
            vals = [_dec(l["fields"][key]) for l in loans]
            vals = [v for v in vals if v is not None]
            return money_str(sum(vals)) if vals else None

        dpds = [l["fields"]["dpd"] for l in loans if isinstance(l["fields"]["dpd"], int)]
        body = {
            "ref": ref,
            "data_source": self.ds.name,
            "calls_ref": sign_calls_ref(self.signer, user.id, [l["fields"].get("loan_account_number") for l in loans],
                                        cust_name, _amounts([l["fields"] for l in loans])),
            "customer": {"available": any(v is not None for v in cust_fields.values()), "fields": cust_fields,
                         "sources": {k: v for k, v in rec.sources.items() if k in CUSTOMER_FIELDS}},
            "loans": loans,
            "kpis": {
                "total_loans": len(loans),
                "total_outstanding": total("outstanding_balance"),
                "total_overdue": total("overdue_amount"),
                "total_emi": total("emi_amount"),
                "total_demand": total("total_demand"),
                "max_dpd": max(dpds) if dpds else None,
            },
            "kpi_sources": {
                "total_loans": formula("COUNT DISTINCT", "loan_account_number"),
                "total_outstanding": formula("SUM", "outstanding_balance"),
                "total_overdue": formula("SUM", "overdue_amount"),
                "total_emi": formula("SUM", "emi_amount"),
                "total_demand": formula("SUM", "total_demand"),
                "max_dpd": formula("MAX", "dpd"),
            },
            "sections": [
                {"key": s.key, "title": s.title, "kind": s.kind, "scope": s.scope, "available": s.available}
                for s in self.ds.sections()
            ],
        }
        return body, groups

    # ------------------------------------------------------------- sections --
    def section(
        self, user: User, ref: str, key: str, *, loan_ref: str | None, page: int, page_size: int,
        sort: str | None, direction: str, filter_field: str | None, filter_value: str | None,
    ) -> tuple[dict[str, Any], list[list[PK]]]:
        groups = self.resolve_customer_ref(user, ref)
        info: SectionInfo | None = next((s for s in self.ds.sections() if s.key == key), None)
        if info is None:
            raise ApiError(404, "not_found", "Unknown section.")
        base = {"key": info.key, "title": info.title, "kind": info.kind, "scope": info.scope,
                "available": info.available, "data_source": self.ds.name, "page": page, "page_size": page_size}
        if not info.available:
            return {**base, "columns": [], "rows": [], "has_more": False}, groups
        target = self.resolve_loan_ref(user, loan_ref, groups) if (loan_ref and info.scope == "loan") else groups
        result = self.ds.section_rows(
            key, target, page=page, page_size=page_size, sort=sort, direction=direction,
            filter_field=filter_field, filter_value=filter_value,
        )
        pii = self._can_pii(user)
        piimap = {c.key: c.pii for c in info.columns}
        money = {c.key for c in info.columns if c.type == "money"}
        rows = [
            {k: (money_str(v) if k in money else mask_value(v, piimap.get(k), pii)) for k, v in r.items()}
            for r in result.rows
        ]
        cols = [{"key": c.key, "label": c.label, "type": c.type, "sortable": c.sortable, "filterable": c.filterable,
                 "source": c.source}
                for c in info.columns]
        return {**base, "columns": cols, "rows": rows, "has_more": result.has_more}, target
