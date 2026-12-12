"""Schema mapping: logical fields → VERIFIED physical tables/columns.

Loaded from YAML, structurally validated with pydantic, then checked against the live
`information_schema` (validate_against_db). Any table or column that does not exist makes the
app refuse to start in MySQL mode, so nothing in the queries can be invented.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, Field, model_validator

from app.services.catalog import CUSTOMER_FIELDS, LOAN_FIELDS, SECTION_KINDS

log = logging.getLogger(__name__)

IDENT = r"^[A-Za-z0-9_$]{1,64}$"


class FieldSpec(BaseModel):
    column: str = Field(pattern=IDENT)
    pii: str | None = None  # override catalog PII class
    label: str | None = None
    type: str | None = None


def _norm_fields(v: Any) -> dict[str, FieldSpec]:
    if v is None:
        return {}
    out = {}
    for k, spec in dict(v).items():
        if spec is None:
            continue
        out[k] = FieldSpec(column=spec) if isinstance(spec, str) else FieldSpec(**spec)
    return out


Fields = Annotated[dict[str, FieldSpec], BeforeValidator(_norm_fields)]


class ColPair(BaseModel):
    lookup_column: str = Field(pattern=IDENT)
    column: str = Field(pattern=IDENT)


class Link(BaseModel):
    """related_table.<column> = lookup_table.<lookup_column> [AND each `also` pair].

    The first pair should be index-leading on the related table. Use `also` when the first
    column alone is not unique to a loan (e.g. a batch code shared by thousands of rows).
    """
    lookup_column: str = Field(pattern=IDENT)
    column: str = Field(pattern=IDENT)
    also: list[ColPair] = []

    @property
    def pairs(self) -> list[tuple[str, str]]:
        """[(related column, lookup column), ...]"""
        return [(self.column, self.lookup_column)] + [(p.column, p.lookup_column) for p in self.also]


class SearchSource(BaseModel):
    """Where a phone / loan number can be matched. Omit `table` for a column on the lookup table."""
    table: str | None = Field(default=None, pattern=IDENT)
    column: str = Field(pattern=IDENT)
    link: Link | None = None

    @model_validator(mode="after")
    def _need_link(self) -> "SearchSource":
        if self.table and not self.link:
            raise ValueError(f"search source on table {self.table!r} needs a `link`")
        return self


class OrderBy(BaseModel):
    column: str = Field(pattern=IDENT)
    dir: Literal["asc", "desc"] = "desc"


class JoinedSource(BaseModel):
    """A 1:1-ish table joined to the lookup row (latest row wins when there are several)."""
    table: str = Field(pattern=IDENT)
    link: Link
    order_by: OrderBy | None = None
    fields: Fields = {}
    cache: bool = False  # small reference table (≤ 5000 rows): load once, refresh every 10 min


class Condition(BaseModel):
    """Test on a lookup-table column: `in` a list of values, or `empty`."""
    column: str = Field(pattern=IDENT)
    in_: list[Any] | None = Field(default=None, alias="in")
    empty: bool | None = None

    def matches(self, row: dict[str, Any]) -> bool:
        v = row.get(self.column)
        if self.empty is not None and (v in (None, "")) != self.empty:
            return False
        if self.in_ is not None and str(v) not in {str(x) for x in self.in_}:
            return False
        return True


class Fallback(BaseModel):
    column: str = Field(pattern=IDENT)
    when: list[Condition] = []  # all must hold (evaluated on the lookup row)


class Derived(BaseModel):
    """A virtual lookup column: `column`, or the first fallback whose conditions hold when it's empty.

    Used where one value is stored in different columns depending on the upload format,
    e.g. older Kotak batches keep the account id in customer_id instead of loan_account_number.
    """
    column: str = Field(pattern=IDENT)
    fallback: list[Fallback] = []

    def physical(self) -> set[str]:
        cols = {self.column}
        for f in self.fallback:
            cols.add(f.column)
            cols |= {c.column for c in f.when}
        return cols

    def value(self, row: dict[str, Any]) -> Any:
        return self.value_and_column(row)[0]

    def value_and_column(self, row: dict[str, Any]) -> tuple[Any, str]:
        """(value, physical column it came from)."""
        v = row.get(self.column)
        if v not in (None, ""):
            return v, self.column
        for f in self.fallback:
            if all(c.matches(row) for c in f.when):
                fv = row.get(f.column)
                if fv not in (None, ""):
                    return fv, f.column
        return v, self.column

    def describe(self) -> str:
        return " / ".join([self.column, *[f.column for f in self.fallback]])


class Lookup(BaseModel):
    table: str = Field(pattern=IDENT)
    primary_key: str = Field(pattern=IDENT)
    phone: list[SearchSource] = []
    loan_account: list[SearchSource] = []
    derived: dict[str, Derived] = {}  # name → virtual column usable as a lookup column / field column

    def physical(self, col: str) -> set[str]:
        return self.derived[col].physical() if col in self.derived else {col}

    def derive(self, rows: list[dict[str, Any]]) -> None:
        for r in rows:
            for name, d in self.derived.items():
                r[name], r[f"__src_{name}"] = d.value_and_column(r)

    def source_of(self, row: dict[str, Any], col: str) -> str:
        """Physical column that supplied `col` on this row (resolves derived columns)."""
        return row.get(f"__src_{col}", col) if col in self.derived else col


class CustomerMap(BaseModel):
    key: str | None = Field(default=None, pattern=IDENT)  # lookup column identifying one customer
    # Fetch ALL lookup rows sharing the key after a match. Needs an index on `key`; set false
    # when it isn't indexed (the key is then used for grouping only).
    expand: bool = True
    fields: Fields = {}  # fields that live on the lookup table
    sources: list[JoinedSource] = []


class LoanMap(BaseModel):
    dedupe_by: str | None = "loan_account_number"  # logical loan field; rows sharing it = one loan
    fields: Fields = {}
    sources: list[JoinedSource] = []


class SectionMap(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
    kind: str
    title: str | None = None
    scope: Literal["loan", "customer"] | None = None
    table: str = Field(pattern=IDENT)
    link: Link
    order_by: OrderBy | None = None
    fields: Fields = {}
    sortable: list[str] = []
    filterable: list[str] = []

    @model_validator(mode="after")
    def _check(self) -> "SectionMap":
        if self.kind not in SECTION_KINDS:
            raise ValueError(f"section {self.key!r}: unknown kind {self.kind!r}")
        for f in [*self.sortable, *self.filterable]:
            if f not in self.fields:
                raise ValueError(f"section {self.key!r}: {f!r} is sortable/filterable but not mapped")
        return self

    @property
    def effective_scope(self) -> str:
        return self.scope or SECTION_KINDS[self.kind].scope

    @property
    def effective_title(self) -> str:
        return self.title or SECTION_KINDS[self.kind].title


class Freshness(BaseModel):
    table: str = Field(pattern=IDENT)
    column: str | None = Field(default=None, pattern=IDENT)


class SchemaMapping(BaseModel):
    version: int = 1
    status: Literal["unverified", "verified"] = "unverified"
    lookup: Lookup
    customer: CustomerMap = CustomerMap()
    loan: LoanMap = LoanMap()
    sections: list[SectionMap] = []
    freshness: Freshness | None = None

    @model_validator(mode="after")
    def _check(self) -> "SchemaMapping":
        unknown = set(self.customer.fields) - set(CUSTOMER_FIELDS)
        for s in self.customer.sources:
            unknown |= set(s.fields) - set(CUSTOMER_FIELDS)
        if unknown:
            raise ValueError(f"unknown customer fields: {sorted(unknown)}")
        unknown = set(self.loan.fields) - set(LOAN_FIELDS)
        for s in self.loan.sources:
            unknown |= set(s.fields) - set(LOAN_FIELDS)
        if unknown:
            raise ValueError(f"unknown loan fields: {sorted(unknown)}")
        keys = [s.key for s in self.sections]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate section keys")
        return self

    @property
    def search_configured(self) -> bool:
        return bool(self.lookup.phone or self.lookup.loan_account)

    # ---- every (table, column) referenced, for live validation -------------
    def referenced_columns(self) -> dict[str, set[str]]:
        refs: dict[str, set[str]] = {}

        lt = self.lookup.table

        def add(t: str, c: str) -> None:
            for col in (self.lookup.physical(c) if t == lt else {c}):
                refs.setdefault(t, set()).add(col)

        add(lt, self.lookup.primary_key)
        for src in [*self.lookup.phone, *self.lookup.loan_account]:
            if src.table:
                add(src.table, src.column)
                add(src.table, src.link.column)  # type: ignore[union-attr]
                add(lt, src.link.lookup_column)  # type: ignore[union-attr]
            else:
                add(lt, src.column)
        if self.customer.key:
            add(lt, self.customer.key)
        for f in [*self.customer.fields.values(), *self.loan.fields.values()]:
            add(lt, f.column)
        for js in [*self.customer.sources, *self.loan.sources]:
            for col, lcol in js.link.pairs:
                add(lt, lcol)
                add(js.table, col)
            if js.order_by:
                add(js.table, js.order_by.column)
            for f in js.fields.values():
                add(js.table, f.column)
        for s in self.sections:
            for col, lcol in s.link.pairs:
                add(lt, lcol)
                add(s.table, col)
            if s.order_by:
                add(s.table, s.order_by.column)
            for f in s.fields.values():
                add(s.table, f.column)
        if self.freshness:
            refs.setdefault(self.freshness.table, set())
            if self.freshness.column:
                add(self.freshness.table, self.freshness.column)
        return refs

    def index_expectations(self) -> list[tuple[str, str, str]]:
        """(table, column, why) — columns that must be index-leading to avoid full scans."""
        out = []
        lt = self.lookup.table
        for src in [*self.lookup.phone, *self.lookup.loan_account]:
            if src.table:
                out.append((src.table, src.column, "search match"))
                out.append((lt, src.link.lookup_column, "search link"))  # type: ignore[union-attr]
            else:
                out.append((lt, src.column, "search match"))
        if self.customer.key and self.customer.expand and self.customer.key not in self.lookup.derived:
            out.append((lt, self.customer.key, "customer expansion"))
        for js in [*self.customer.sources, *self.loan.sources]:
            if not js.cache:
                out.append((js.table, js.link.column, "joined source link"))
        for s in self.sections:
            out.append((s.table, s.link.column, f"section {s.key} link"))
        return out


def load_mapping(path: Path) -> SchemaMapping:
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return SchemaMapping.model_validate(raw)


class MappingValidationReport(BaseModel):
    ok: bool
    missing: list[str] = []
    unindexed: list[str] = []
    server_version: str | None = None
    leading_index: list[tuple[str, str]] = []  # (table, column) pairs that lead some index


def validate_against_db(mapping: SchemaMapping, select, db_name: str) -> MappingValidationReport:  # noqa: ANN001
    """`select(sql, params)` is a read-only query function. Checks columns exist + indexes."""
    tables = sorted(mapping.referenced_columns())
    if not tables:
        return MappingValidationReport(ok=True)
    tparams = {f"t{i}": t for i, t in enumerate(tables)}
    tin = "(" + ", ".join(f":{k}" for k in tparams) + ")"
    cols = select(
        "SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA = :db AND TABLE_NAME IN {tin}",
        {"db": db_name, **tparams},
    )
    have: dict[str, set[str]] = {}
    for r in cols:
        have.setdefault(r["t"], set()).add(r["c"])
    missing = []
    for t, cs in mapping.referenced_columns().items():
        if t not in have:
            missing.append(f"table {t}")
            continue
        missing += [f"{t}.{c}" for c in sorted(cs - have[t])]

    idx = select(
        "SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM information_schema.STATISTICS "
        f"WHERE TABLE_SCHEMA = :db AND TABLE_NAME IN {tin} AND SEQ_IN_INDEX = 1",
        {"db": db_name, **tparams},
    )
    leading = {(r["t"], r["c"]) for r in idx}
    unindexed = sorted({f"{t}.{c} ({why})" for t, c, why in mapping.index_expectations() if (t, c) not in leading})
    return MappingValidationReport(ok=not missing, missing=missing, unindexed=unindexed, leading_index=sorted(leading))
