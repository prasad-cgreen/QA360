"""Data source interface shared by the live MySQL source and the mock source."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from app.services.normalize import NormalizedQuery

PK = Any  # lookup-table primary key value (int or str), JSON-serializable


@dataclass
class LoanRecord:
    pks: list[PK]  # every lookup row that represents this loan, newest first
    fields: dict[str, Any]
    sources: dict[str, str] = field(default_factory=dict)  # field → "table.column" the value came from


@dataclass
class CustomerRecord:
    fields: dict[str, Any]
    loans: list[LoanRecord] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)  # field → "table.column" the value came from


@dataclass
class SearchOutcome:
    customers: list[CustomerRecord]
    truncated: bool = False


@dataclass
class ColumnDef:
    key: str
    label: str
    type: str
    pii: str | None = None
    sortable: bool = False
    filterable: bool = False
    source: str | None = None  # "table.column"


@dataclass
class SectionInfo:
    key: str
    kind: str
    title: str
    scope: str
    available: bool
    columns: list[ColumnDef] = field(default_factory=list)


@dataclass
class SectionPage:
    rows: list[dict[str, Any]]
    has_more: bool


@dataclass
class CallList:
    """Calls (cdr_outcomes rows) for some account numbers in a date range, newest first.

    Each row carries `id` (and `dossier_code` when the table has it) plus every *available*
    call-detail column, keyed by column name.
    `missing_columns` lists requested columns the connected database does not have.
    """
    rows: list[dict[str, Any]]
    missing_columns: list[str]
    truncated: bool


@dataclass
class TranscriptRecord:
    status: str | None
    transcription: str | None
    final_disposition: str | None = None
    disposition_name: str | None = None
    reason: str | None = None
    updated_at: Any = None


class DataSource(Protocol):
    name: str  # "mock" | "mysql"

    def start(self) -> None: ...
    def stop(self) -> None: ...
    @property
    def mapping_status(self) -> str: ...
    def search(self, q: NormalizedQuery, max_customers: int) -> SearchOutcome: ...
    def load_customer(self, loan_groups: list[list[PK]]) -> CustomerRecord | None: ...
    def sections(self) -> list[SectionInfo]: ...
    def section_rows(
        self, key: str, loan_groups: list[list[PK]], *, page: int, page_size: int,
        sort: str | None, direction: str, filter_field: str | None, filter_value: str | None,
    ) -> SectionPage: ...
    def freshness(self) -> dict[str, Any]: ...
    def status(self) -> dict[str, Any]: ...
    # --- call details (recordings + transcripts) ---
    def account_has_calls(self, account: str) -> bool: ...
    def calls(self, accounts: list[str], date_from: date | None, date_to: date | None, limit: int) -> CallList: ...
    def agent_performance(
        self, agent_id: str | None, agent_name: str | None, day: date
    ) -> tuple[list[dict[str, Any]], str | None, list[str]]:
        """APR rows for one agent-day, how they matched ("agent_id"/"agent_name"), and missing APR columns."""
        ...
    def final_dispositions(self, calls: list[tuple[int, str | None]]) -> dict[int, str]:
        """(cdr_outcomes.id, dossier_code) → transcriptions.final_disposition (AI disposition), where one exists."""
        ...
    def apr_coverage(self) -> tuple[date | None, date | None]:
        """First and last apr_records.call_date uploaded (None, None when there is no APR data)."""
        ...
    def call_transcript(self, calls: list[tuple[int, str | None]]) -> TranscriptRecord | None:
        """calls: (cdr_outcomes.id, cdr_outcomes.dossier_code) of one recording and any duplicate rows of it."""
        ...


def format_duration(v: timedelta) -> str:
    """MySQL TIME arrives as timedelta; render it as [-]HH:MM:SS like the database shows it."""
    total = int(v.total_seconds())
    sign = "-" if total < 0 else ""
    h, rem = divmod(abs(total), 3600)
    m, s = divmod(rem, 60)
    return f"{sign}{h:02d}:{m:02d}:{s:02d}"


def to_json_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, timedelta):
        return format_duration(v)
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return None  # never ship binary blobs
    return v


def money_str(v: Any) -> str | None:
    if v is None or v == "":
        return None
    try:
        return format(Decimal(str(v)).quantize(Decimal("0.01")), "f")
    except Exception:
        return None
