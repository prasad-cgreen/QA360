"""MOCK data source: clearly labelled synthetic data for UI development and demos.

Nothing here comes from or resembles the real database. Every response carries
`data_source: "mock"` and the UI shows a MOCK DATA banner. Test inputs:
  phones 9000000001 … 9000000008   |   loans MOCK-LN-0001 … (see /docs/SETUP.md)
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.core.errors import ApiError
from app.datasource.base import (
    PK, CallList, ColumnDef, CustomerRecord, LoanRecord, SearchOutcome, SectionInfo, SectionPage, TranscriptRecord,
    money_str,
)
from app.services.catalog import SECTION_KINDS
from app.services.normalize import NormalizedQuery

_FIRST = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Sara", "Vikram", "Isha", "Neel", "Tara"]
_LAST = ["Mockwala", "Testkar", "Sampleton", "Demodia", "Fakhri", "Placeholder"]
_PRODUCTS = [("Two Wheeler Loan", "Secured"), ("Consumer Durable Loan", "Unsecured"),
             ("Personal Loan", "Unsecured"), ("Mobile Phone EMI", "Unsecured")]
_CITIES = [("Pune", "Maharashtra", "411001"), ("Nagpur", "Maharashtra", "440001"), ("Indore", "Madhya Pradesh", "452001")]
_AGENTS = ["Agent Alpha (mock)", "Agent Bravo (mock)", "Agent Charlie (mock)"]
MOCK_CALLS_ONLY_ACCOUNT = "MOCK-CALLS-0001"  # has dialer calls but no loan row


class MockDataSource:
    name = "mock"
    mapping_status = "mock"

    def __init__(self) -> None:
        self._rng = random.Random(360)
        self.customers: list[dict[str, Any]] = []
        self.loans: dict[int, dict[str, Any]] = {}  # pk → loan row
        self.sections_data: dict[str, dict[int, list[dict[str, Any]]]] = {k: {} for k in SECTION_KINDS}
        self._build()
        self.call_rows: list[dict[str, Any]] = []
        self.transcripts: dict[int, TranscriptRecord] = {}
        self._build_calls()

    def start(self) -> None: ...
    def stop(self) -> None: ...

    # ------------------------------------------------------------- dataset --
    def _build(self) -> None:
        rng = self._rng
        today = date(2026, 11, 24)
        pk = 1000
        loan_no = 1
        for i in range(8):
            city, state, pin = _CITIES[i % len(_CITIES)]
            cust = {
                "customer_id": f"MOCK-C-{i + 1:04d}",
                "name": f"{_FIRST[i % len(_FIRST)]} {_LAST[i % len(_LAST)]}",
                "mobile": f"90000000{i + 1:02d}",
                "alternate_mobile": f"80000000{i + 1:02d}" if i % 2 == 0 else None,
                "email": f"customer{i + 1}@example.invalid",
                "address": f"Flat {10 + i}, Sample Residency, Demo Road, {city} {pin}",
                "city": city, "state": state, "pincode": pin,
                "status": ["Active", "Active", "Delinquent", "Active", "Closed", "Active", "Delinquent", "Active"][i],
                "_loans": [],
            }
            # customer 3 shares a phone number with customer 4 (exercise "multiple matching customers")
            if i == 3:
                cust["mobile"] = "9000000003"
            n_loans = [1, 2, 3, 1, 1, 2, 1, 2][i]
            for j in range(n_loans):
                product, ltype = _PRODUCTS[(i + j) % len(_PRODUCTS)]
                sanctioned = Decimal(rng.choice([45000, 80000, 125000, 210000, 350000]))
                tenure = rng.choice([12, 18, 24, 36])
                emi = (sanctioned * Decimal("1.18") / tenure).quantize(Decimal("1"))
                paid = rng.randint(2, tenure - 1)
                dpd = rng.choice([0, 0, 0, 15, 32, 64, 95, 120]) if cust["status"] != "Closed" else 0
                overdue = emi * (dpd // 30 + (1 if dpd else 0)) if dpd else Decimal(0)
                outstanding = max(sanctioned * Decimal("1.18") - emi * paid, Decimal(0)).quantize(Decimal("0.01"))
                lan = f"MOCK-LN-{loan_no:04d}"
                loan_no += 1
                # loan appears in 1-2 monthly allocation files → duplicate lookup rows (dedupe test)
                pks = []
                for alloc in range(rng.choice([1, 2])):
                    pk += 1
                    pks.append(pk)
                    self.loans[pk] = {
                        "pk": pk, "customer_idx": i,
                        "loan_account_number": lan, "loan_type": ltype, "product": product,
                        "lender": "Mock Lender Ltd", "sanctioned_amount": sanctioned,
                        "disbursal_date": (today - timedelta(days=30 * paid + 12)).isoformat(),
                        "tenure_months": tenure, "outstanding_balance": outstanding if cust["status"] != "Closed" else Decimal(0),
                        "emi_amount": emi, "overdue_amount": overdue, "dpd": dpd,
                        "bucket": "Current" if dpd == 0 else ("1-30" if dpd <= 30 else "31-60" if dpd <= 60 else "61-90" if dpd <= 90 else "90+"),
                        "loan_status": "Closed" if cust["status"] == "Closed" else ("Overdue" if dpd else "Regular"),
                        "allocation_code": f"MOCK{alloc}{i}{j}",
                        "allocated_on": (today.replace(day=1) - timedelta(days=31 * alloc)).isoformat(),
                    }
                pks.sort(reverse=True)
                cust["_loans"].append(pks)
                self._gen_sections(pks[0], lan, emi, paid, dpd, today, cust)
            self.customers.append(cust)

    def _gen_sections(self, pk: int, lan: str, emi: Decimal, paid: int, dpd: int, today: date, cust: dict) -> None:
        rng = self._rng
        pays = []
        for m in range(paid):
            d = datetime(today.year, today.month, 5, 10, 30, tzinfo=timezone.utc) - timedelta(days=30 * (m + (dpd // 30)))
            failed = rng.random() < 0.12
            pays.append({
                "payment_date": (d + timedelta(hours=rng.randint(0, 48))).isoformat(),
                "amount": money_str(emi), "reference": f"MOCKTXN{pk}{m:03d}",
                "method": rng.choice(["NACH", "UPI", "Cash", "Net Banking"]),
                "status": "Failed" if failed else "Success",
                "remarks": "Bounce: insufficient funds (mock)" if failed else None,
                "loan_account_number": lan,
            })
        self.sections_data["payments"][pk] = pays
        cols = []
        if dpd:
            for k in range(rng.randint(4, 12)):
                d = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) - timedelta(days=k * 3, hours=rng.randint(1, 9))
                disp = rng.choice(["PTP", "RNR", "Call Back", "Refused to Pay", "Partial Paid", "Switched Off"])
                cols.append({
                    "event_date": d.isoformat(), "agent": rng.choice(_AGENTS), "disposition": disp,
                    "collection_status": "Open" if k else "Follow-up",
                    "ptp_date": (d.date() + timedelta(days=5)).isoformat() if disp == "PTP" else None,
                    "ptp_amount": money_str(emi) if disp == "PTP" else None,
                    "next_followup": (d + timedelta(days=2)).isoformat(),
                    "remarks": f"Mock remark: {disp.lower()} recorded.", "loan_account_number": lan,
                })
        self.sections_data["collections"][pk] = cols
        comms = []
        for k in range(rng.randint(5, 14)):
            ch = rng.choice(["sms", "whatsapp", "email", "call"])
            d = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) - timedelta(days=k * 4, hours=rng.randint(0, 20))
            comms.append({
                "sent_at": d.isoformat(), "channel": ch, "direction": "outbound" if ch != "call" or k % 3 else "inbound",
                "recipient": cust["email"] if ch == "email" else cust["mobile"],
                "message": {"sms": "EMI reminder template (mock)", "whatsapp": "Payment link template (mock)",
                            "email": "Overdue notice template (mock)", "call": "Collection call (mock)"}[ch],
                "delivery_status": rng.choice(["Delivered", "Delivered", "Read", "Failed", "Pending"]) if ch != "call"
                else rng.choice(["Connected", "No Answer", "Busy"]),
                "response": rng.choice([None, None, "Will pay by Friday", "Requested callback"]),
                "loan_account_number": lan,
            })
        self.sections_data["communications"][pk] = comms
        self.sections_data["contacts"][pk] = [
            {"contact_type": "Mobile", "value": cust["mobile"], "is_primary": True, "source": "Application",
             "updated_at": "2026-01-10T09:00:00+00:00"},
        ] + ([{"contact_type": "Alternate", "value": cust["alternate_mobile"], "is_primary": False,
               "source": "Field visit", "updated_at": "2026-06-02T12:00:00+00:00"}] if cust["alternate_mobile"] else [])

    def _build_calls(self) -> None:
        """Synthetic dialer calls per loan account, plus one account that has calls but no loan row.

        Recording links point at an .invalid host, so the player demonstrates the "can't be played" state.
        """
        rng = random.Random(4242)  # separate generator: keeps the loan dataset above unchanged
        accounts = sorted({row["loan_account_number"] for row in self.loans.values()}) + [MOCK_CALLS_ONLY_ACCOUNT]
        call_id = 900000
        for acct in accounts:
            for k in range(rng.randint(3, 7)):
                call_id += 1
                d = date(2026, 11, 24) - timedelta(days=k * 9 + rng.randint(0, 5))
                answered = k % 3 != 1
                self.call_rows.append({
                    "id": call_id, "account_id": acct, "employee_code": f"MOCK-EMP-{k % 3 + 1:02d}",
                    "call_type": rng.choice(["Predictive", "Progressive", "Manual"]),
                    "connected_to_agent": rng.choice(_AGENTS) if answered else None,
                    "campaign_name": "Mock Collections Campaign", "list_name": "MOCK_LIST",
                    "call_status": "Answered" if answered else rng.choice(["Unanswered", "Missed"]),
                    "hangup_cause": "Normal Clearing" if answered else "Normal unspecified",
                    "disposition_code": "PTP" if answered else "RNR",
                    "disposition_name": "Promise to Pay" if answered else "Ringing No Response",
                    "sub_disposition_code": "PTP-W" if answered else None,
                    "sub_disposition_name": "Will pay this week" if answered else None,
                    "wrap_up_duration_dcold": "00:00:05" if answered else "---",
                    "disposition_note": "Mock note: customer agreed to pay (synthetic)." if answered else None,
                    "call_start_date": d, "call_start_time": timedelta(hours=10 + k % 6, minutes=rng.randint(0, 59)),
                    "answer_duration": timedelta(seconds=rng.randint(20, 240)) if answered else None,
                    "wrap_up_duration": timedelta(seconds=rng.randint(0, 9)) if answered else None,
                    # one answered call per account has a placeholder instead of a link (exercises filtering)
                    "recording_url": "-" if (answered and k == 2) else
                    (f"https://recordings.example.invalid/mock/{call_id}.mp3" if answered else None),
                    # uploaded the same night, or (every 4th call) re-uploaded weeks later
                    "created_at": datetime.combine(d, datetime.min.time()) + timedelta(hours=22 + (k % 4 == 3) * 24 * 20),
                })
                if answered and k != 2:
                    status = "complete" if k % 4 != 3 else "failed"
                    self.transcripts[call_id] = TranscriptRecord(
                        status=status,
                        transcription="Agent: Hello, this is a mock collections call.\nCustomer: I will pay this week."
                        if status == "complete" else None,
                        final_disposition="PTP" if status == "complete" else None,
                    )

    # -------------------------------------------------------------- search --
    def _customer_record(self, cust: dict, loan_groups: list[list[PK]] | None = None) -> CustomerRecord:
        groups = loan_groups if loan_groups is not None else cust["_loans"]
        loans = []
        for pks in groups:
            pks = [p for p in pks if p in self.loans]
            if not pks:
                continue
            row = self.loans[pks[0]]
            fields = {k: v for k, v in row.items() if k not in ("pk", "customer_idx")}
            for k in ("sanctioned_amount", "outstanding_balance", "emi_amount", "overdue_amount"):
                fields[k] = money_str(fields[k])
            loans.append(LoanRecord(pks=pks, fields=fields, sources=_mock_sources(fields)))
        cfields = {k: v for k, v in cust.items() if not k.startswith("_")}
        return CustomerRecord(fields=cfields, loans=loans, sources=_mock_sources(cfields))

    def search(self, nq: NormalizedQuery, max_customers: int) -> SearchOutcome:
        if nq.type == "phone":
            hits = [c for c in self.customers if c["mobile"] in nq.variants or c["alternate_mobile"] in nq.variants]
        else:
            idx = {row["customer_idx"] for row in self.loans.values() if row["loan_account_number"].upper() in nq.variants}
            hits = [self.customers[i] for i in sorted(idx)]
        return SearchOutcome(
            customers=[self._customer_record(c) for c in hits[:max_customers]], truncated=len(hits) > max_customers
        )

    def load_customer(self, loan_groups: list[list[PK]]) -> CustomerRecord | None:
        pks = [p for g in loan_groups for p in g if p in self.loans]
        if not pks:
            return None
        return self._customer_record(self.customers[self.loans[pks[0]]["customer_idx"]], loan_groups)

    # ------------------------------------------------------------ sections --
    def sections(self) -> list[SectionInfo]:
        out = []
        for key in ("payments", "collections", "communications", "contacts", "addresses"):
            kind = SECTION_KINDS[key]
            available = key != "addresses"  # demonstrates the "not available" state
            cols = [
                ColumnDef(k, f.label, f.type, f.pii,
                          sortable=f.type in ("date", "datetime", "money"),
                          filterable=f.type == "status", source=f"mock.{key}.{k}")
                for k, f in kind.fields.items()
            ]
            if kind.scope == "loan":
                cols.insert(0, ColumnDef("loan_account_number", "Loan Account No.", "text", source="mock.loan.loan_account_number"))
            out.append(SectionInfo(key, key, kind.title, kind.scope, available, cols if available else []))
        return out

    def section_rows(
        self, key: str, loan_groups: list[list[PK]], *, page: int, page_size: int,
        sort: str | None, direction: str, filter_field: str | None, filter_value: str | None,
    ) -> SectionPage:
        info = next((s for s in self.sections() if s.key == key), None)
        if info is None or not info.available:
            raise ApiError(404, "not_found", "This section is not available.")
        cols = {c.key: c for c in info.columns}
        rows: list[dict[str, Any]] = []
        seen = set()
        for g in loan_groups:
            for pk in g:
                if pk in self.sections_data[key] and (key != "contacts" or "c" not in seen):
                    rows += self.sections_data[key][pk]
                    if key == "contacts":
                        seen.add("c")
        if filter_field:
            if filter_field not in cols or not cols[filter_field].filterable:
                raise ApiError(400, "invalid_query", "That column can't be filtered.", field="filter_field")
            rows = [r for r in rows if str(r.get(filter_field)) == filter_value]
        sort_key = sort or next((c.key for c in info.columns if c.type in ("datetime", "date")), None)
        if sort and (sort not in cols or not cols[sort].sortable):
            raise ApiError(400, "invalid_query", "That column can't be sorted.", field="sort")
        if sort_key:
            rev = direction != "asc" if sort else True
            is_money = cols[sort_key].type == "money"
            present = [r for r in rows if r.get(sort_key) not in (None, "")]
            present.sort(key=lambda r: Decimal(r[sort_key]) if is_money else str(r[sort_key]), reverse=rev)
            rows = present + [r for r in rows if r.get(sort_key) in (None, "")]  # nulls last
        start = (page - 1) * page_size
        return SectionPage(rows=rows[start:start + page_size], has_more=len(rows) > start + page_size)

    # -------------------------------------------------------- call details --
    def account_has_calls(self, account: str) -> bool:
        return any(r["account_id"].upper() == account.upper() for r in self.call_rows)

    def calls(self, accounts: list[str], date_from: date | None, date_to: date | None, limit: int) -> CallList:
        want = {a.upper() for a in accounts}
        rows = [
            dict(r) for r in self.call_rows
            if r["account_id"].upper() in want
            and (date_from is None or date_to is None or date_from <= r["call_start_date"] <= date_to)
        ]
        rows.sort(key=lambda r: (r["call_start_date"], r["call_start_time"], r["created_at"], r["id"]), reverse=True)
        return CallList(rows=rows[:limit], missing_columns=[], truncated=len(rows) > limit)

    def agent_performance(
        self, agent_id: str | None, agent_name: str | None, day: date
    ) -> tuple[list[dict[str, Any]], str | None, list[str]]:
        """Synthetic APR: every mock agent has a row on every day they took a mock call; "Agent Alpha"
        also has an extra no-call login session (like the real exports)."""
        if not agent_name or not any(r["connected_to_agent"] == agent_name and r["call_start_date"] == day
                                     for r in self.call_rows):
            return [], None, []
        seed = sum(map(ord, agent_name)) + day.toordinal()
        main = {
            "agent_id": agent_id, "agent_name": agent_name, "upload_file": "Mock APR.xlsx",
            "total_calls": 120 + seed % 40, "answered_calls": 110 + seed % 30, "abandoned_calls": seed % 7,
            "customer_disconnect": 30 + seed % 25, "connected_percentage": Decimal("96.00"),
            "total_talk_time": timedelta(hours=1, minutes=seed % 50), "total_wrapup_time": timedelta(minutes=20 + seed % 15),
            "total_handling_time": timedelta(hours=1, minutes=30 + seed % 20), "total_pause_time": timedelta(hours=1, minutes=40),
            "total_idle_time": timedelta(hours=6, minutes=seed % 50), "total_login_duration": timedelta(hours=10, minutes=15),
            "total_agent_ring_time": timedelta(minutes=2, seconds=30), "avg_talk_time": timedelta(seconds=30 + seed % 20),
            "avg_wrapup_time": timedelta(seconds=10), "avg_handling_time": timedelta(seconds=45),
            "pickup_time": timedelta(seconds=20), "avg_pickup_time": timedelta(0),
            "first_login_time": timedelta(hours=8, minutes=35), "last_logout_time": timedelta(hours=18, minutes=58),
        }
        rows = [main]
        if agent_name.startswith("Agent Alpha"):
            rows.append({"agent_id": agent_id, "agent_name": agent_name, "total_calls": 0, "answered_calls": 0,
                         "total_login_duration": timedelta(minutes=4), "first_login_time": timedelta(hours=9, minutes=39),
                         "last_logout_time": timedelta(hours=9, minutes=43)})
        return rows, "agent_name", []

    def apr_coverage(self) -> tuple[date | None, date | None]:
        """Synthetic APR exists for every day with an answered mock call."""
        days = [r["call_start_date"] for r in self.call_rows if r.get("connected_to_agent")]
        return (min(days), max(days)) if days else (None, None)

    def final_dispositions(self, calls: list[tuple[int, str | None]]) -> dict[int, str]:
        return {cid: t.final_disposition for cid, _ in calls
                if (t := self.transcripts.get(cid)) is not None and t.final_disposition}

    def call_transcript(self, calls: list[tuple[int, str | None]]) -> TranscriptRecord | None:
        found = [self.transcripts[cid] for cid, _ in calls if cid in self.transcripts]
        return next((t for t in found if t.transcription), found[0] if found else None)

    def freshness(self) -> dict[str, Any]:
        return {"last_updated": datetime.now(timezone.utc).replace(microsecond=0).isoformat(), "source": "mock"}

    def status(self) -> dict[str, Any]:
        return {
            "tunnel": {"state": "disabled", "since": None, "reconnects": 0},
            "database": {"reachable": True, "latency_ms": 0.0, "server_version": "mock"},
        }


def _mock_sources(fields: dict[str, Any]) -> dict[str, str]:
    """Synthetic data has no real table; label the origin plainly."""
    return {k: f"mock.{k}" for k, v in fields.items() if v not in (None, "")}
