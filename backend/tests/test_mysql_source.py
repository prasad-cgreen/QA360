"""Exercises the real MySQL query builder against an SQLite fixture.

SQLite accepts MySQL-style backtick identifiers and LIMIT/OFFSET, so the generated SQL runs
unchanged. information_schema validation is MySQL-only, so it is bypassed here and tested
separately with a fake `select`. Table/column names in the FIXTURE are illustrative test
data, not claims about the real schema.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from app.core.config import Settings
from app.core.errors import ApiError
from app.datasource.mysql_source import MySQLDataSource
from app.services.mapping import SchemaMapping, validate_against_db
from app.services.normalize import classify

MAPPING = {
    "status": "verified",
    "lookup": {
        "table": "lk",
        "primary_key": "id",
        "phone": [{"column": "mob"}, {"table": "contacts", "column": "num", "link": {"column": "cust", "lookup_column": "cust_ref"}}],
        "loan_account": [{"column": "acct"}],
    },
    "customer": {
        "key": "cust_ref",
        "fields": {"name": "cname", "mobile": "mob"},
        "sources": [{"table": "profiles", "link": {"column": "cust", "lookup_column": "cust_ref"},
                     "order_by": {"column": "updated", "dir": "desc"}, "fields": {"email": "mail", "status": "st"}}],
    },
    "loan": {"fields": {"loan_account_number": "acct", "outstanding_balance": "pos", "dpd": "dpd",
                        "allocation_code": "code"}},
    "sections": [{
        "key": "communications", "kind": "communications", "table": "msgs",
        "link": {"column": "lk_id", "lookup_column": "id"},
        "order_by": {"column": "ts", "dir": "desc"},
        "fields": {"sent_at": "ts", "channel": "ch", "recipient": "rcpt"},
        "sortable": ["sent_at"], "filterable": ["channel"],
    }],
}


@pytest.fixture()
def ds(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'biz.db').as_posix()}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE lk (id INTEGER PRIMARY KEY, cust_ref TEXT, cname TEXT, mob TEXT, acct TEXT, pos NUMERIC, dpd INT, code TEXT)"))
        c.execute(text("CREATE TABLE contacts (cust TEXT, num TEXT)"))
        c.execute(text("CREATE TABLE profiles (cust TEXT, mail TEXT, st TEXT, updated TEXT)"))
        c.execute(text("CREATE TABLE msgs (lk_id INT, ts TEXT, ch TEXT, rcpt TEXT)"))
        c.execute(text("INSERT INTO lk VALUES "
                       "(1,'C1','Asha','+919800000001','LN1',1000.5,0,'A1'),"
                       "(2,'C1','Asha','+919800000001','LN1',900.25,30,'A2'),"  # re-allocation of LN1
                       "(3,'C1','Asha',NULL,'LN2',500,0,'A2'),"
                       "(4,'C2','Ravi','9800000002','LN3',10,5,'A2')"))
        c.execute(text("INSERT INTO contacts VALUES ('C2','09800000009')"))
        c.execute(text("INSERT INTO profiles VALUES ('C1','old@x.in','Old','2025-01-01'),('C1','new@x.in','Active','2026-01-01')"))
        for i in range(7):
            c.execute(text("INSERT INTO msgs VALUES (1, :ts, 'sms', '+919800000001')"), {"ts": f"2026-01-0{i + 1}"})
        c.execute(text("INSERT INTO msgs VALUES (2, '2026-02-01', 'email', 'a@x.in')"))
        c.execute(text("INSERT INTO msgs VALUES (3, '2026-03-01', 'call', '+919800000001')"))
    s = Settings(_env_file=None, app_secret_key="x" * 40, data_source="mock")
    src = MySQLDataSource(s, SchemaMapping.model_validate(MAPPING))
    src.db.engine = eng
    src._validated = True  # information_schema checks are MySQL-only (see test below)
    return src


def nq(v, t="auto"):
    # Fixture loan numbers are short ("LN3"), so use a looser pattern than production.
    return classify(v, t, cc="91", length=10, loan_pattern=r"^[A-Za-z0-9\-/]{2,40}$")


def test_phone_search_groups_by_customer_and_dedupes(ds):
    out = ds.search(nq("9800000001"), 25)
    assert len(out.customers) == 1
    c = out.customers[0]
    assert c.fields["name"] == "Asha"
    assert "email" not in c.fields  # search results skip non-cached joined sources (speed)
    full = ds.load_customer([l.pks for l in c.loans])  # the overview applies them
    assert full.fields["email"] == "new@x.in" and full.fields["status"] == "Active"  # latest profile wins
    lans = {l.fields["loan_account_number"]: l for l in c.loans}
    assert set(lans) == {"LN1", "LN2"}  # LN2 found via customer-key expansion, LN1 deduped
    assert lans["LN1"].pks == [2, 1]  # newest first
    assert lans["LN1"].fields["dpd"] == 30 and lans["LN1"].fields["allocation_code"] == "A2"


def test_phone_search_via_related_table(ds):
    out = ds.search(nq("9800000009"), 25)
    assert [c.fields["name"] for c in out.customers] == ["Ravi"]


def test_loan_search_case_insensitive_input(ds):
    out = ds.search(nq("ln3", "loan"), 25)
    assert out.customers and out.customers[0].loans[0].fields["loan_account_number"] == "LN3"


def test_sections_paging_sort_filter(ds):
    groups = [l.pks for l in ds.search(nq("9800000001"), 25).customers[0].loans]
    p1 = ds.section_rows("communications", groups, page=1, page_size=4, sort=None, direction="desc",
                         filter_field=None, filter_value=None)
    assert len(p1.rows) == 4 and p1.has_more
    assert p1.rows[0]["sent_at"] == "2026-03-01" and p1.rows[0]["loan_account_number"] == "LN2"
    allrows = ds.section_rows("communications", groups, page=1, page_size=50, sort="sent_at", direction="asc",
                              filter_field="channel", filter_value="sms")
    assert len(allrows.rows) == 7 and allrows.rows[0]["sent_at"] == "2026-01-01"
    assert {r["loan_account_number"] for r in allrows.rows} == {"LN1"}
    with pytest.raises(ApiError):
        ds.section_rows("communications", groups, page=1, page_size=5, sort="recipient", direction="asc",
                        filter_field=None, filter_value=None)


def test_unmapped_sections_reported_unavailable(ds):
    secs = {s.key: s.available for s in ds.sections()}
    assert secs["communications"] is True and secs["payments"] is False and secs["addresses"] is False


def test_search_not_configured():
    m = SchemaMapping.model_validate({"lookup": {"table": "dossier", "primary_key": "id"}})
    src = MySQLDataSource(Settings(_env_file=None, app_secret_key="x" * 40), m)
    with pytest.raises(ApiError) as e:
        src.search(nq("9800000001"), 25)
    assert e.value.code == "search_not_configured"


def test_validate_against_db_detects_missing_and_unindexed():
    m = SchemaMapping.model_validate(MAPPING)
    present = {"lk": ["id", "cust_ref", "cname", "mob", "acct", "pos", "dpd", "code"],
               "contacts": ["cust", "num"], "profiles": ["cust", "mail", "st", "updated"],
               "msgs": ["lk_id", "ts", "ch"]}  # msgs.rcpt missing

    def fake_select(sql, params):
        if "COLUMNS" in sql:
            return [{"t": t, "c": c} for t, cs in present.items() for c in cs]
        return [{"t": "lk", "c": "id"}, {"t": "lk", "c": "mob"}, {"t": "lk", "c": "acct"}]

    rep = validate_against_db(m, fake_select, "db")
    assert not rep.ok and rep.missing == ["msgs.rcpt"]
    assert any(u.startswith("lk.cust_ref") for u in rep.unindexed)
    assert any(u.startswith("msgs.lk_id") for u in rep.unindexed)


def test_mapping_rejects_unknown_fields_and_bad_identifiers():
    with pytest.raises(Exception):
        SchemaMapping.model_validate({"lookup": {"table": "dossier", "primary_key": "id"},
                                      "loan": {"fields": {"made_up_field": "x"}}})
    with pytest.raises(Exception):
        SchemaMapping.model_validate({"lookup": {"table": "dossier; drop", "primary_key": "id"}})


def test_shipped_mapping_file_is_valid():
    from pathlib import Path
    from app.services.mapping import load_mapping
    m = load_mapping(Path(__file__).resolve().parents[1] / "config" / "schema_mapping.yaml")
    assert m.lookup.table == "dossier" and m.status == "verified"
    assert {s.key for s in m.sections} >= {"payments", "calling", "dialer_calls"}
    assert all(len(s.link.pairs) == 2 for s in m.sections if s.link.column == "dossier_code")  # never batch-code alone


# ---- composite links, cached sources, grouping without expansion -------------------
COMPOSITE = {
    "lookup": {"table": "dz", "primary_key": "id", "phone": [{"column": "ph"}], "loan_account": [{"column": "lan"}]},
    "customer": {"key": "cid", "expand": False, "fields": {"name": "nm"}},
    "loan": {"fields": {"loan_account_number": "lan", "allocation_code": "code"},
             "sources": [{"table": "lenders", "cache": True, "link": {"column": "id", "lookup_column": "lender_id"},
                          "fields": {"lender": "name"}}]},
    "sections": [{"key": "payments", "kind": "payments", "table": "paid",
                  "link": {"column": "code", "lookup_column": "code",
                           "also": [{"column": "ref", "lookup_column": "lan"}]},
                  "order_by": {"column": "dt", "dir": "desc"}, "fields": {"payment_date": "dt", "amount": "amt"}}],
}


@pytest.fixture()
def cds(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'c.db').as_posix()}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE dz (id INTEGER PRIMARY KEY, cid TEXT, nm TEXT, ph TEXT, lan TEXT, code TEXT, lender_id INT)"))
        c.execute(text("CREATE TABLE lenders (id INT, name TEXT)"))
        c.execute(text("CREATE TABLE paid (code TEXT, ref TEXT, dt TEXT, amt NUMERIC)"))
        c.execute(text("INSERT INTO dz VALUES (1,'C1','Asha','9800000001','LN1','B1',7),(2,'C1','Asha','9800000001','LN2','B1',8),"
                       "(3,'C9','Other','9811111111','LN3','B1',7),(4,'C1','Asha','9822222222','LN4','B2',7)"))
        c.execute(text("INSERT INTO lenders VALUES (7,'Lender Seven'),(8,'Lender Eight')"))
        # batch B1 is shared by three loans; only (B1, LN1) rows belong to LN1
        c.execute(text("INSERT INTO paid VALUES ('B1','LN1','2026-01-01',100),('B1','LN1','2026-02-01',200),"
                       "('B1','LN3','2026-03-01',999),('B2','LN1','2026-04-01',555)"))
    src = MySQLDataSource(Settings(_env_file=None, app_secret_key="x" * 40), SchemaMapping.model_validate(COMPOSITE))
    src.db.engine = eng
    src._validated = True
    return src


def test_composite_link_never_leaks_other_loans_in_same_batch(cds):
    cust = cds.search(nq("9800000001"), 25).customers[0]
    ln1 = next(l for l in cust.loans if l.fields["loan_account_number"] == "LN1")
    page = cds.section_rows("payments", [ln1.pks], page=1, page_size=10, sort=None, direction="desc",
                            filter_field=None, filter_value=None)
    assert [str(r["amount"]) for r in page.rows] == ["200", "100"]  # not 999 (LN3, same batch) nor 555 (other batch)
    assert {r["loan_account_number"] for r in page.rows} == {"LN1"}


def test_no_expansion_when_disabled_and_cached_lookup(cds):
    out = cds.search(nq("9800000001"), 25)
    assert len(out.customers) == 1
    loans = {l.fields["loan_account_number"]: l.fields["lender"] for l in out.customers[0].loans}
    assert loans == {"LN1": "Lender Seven", "LN2": "Lender Eight"}  # LN4 (same cid, other phone) not pulled in
    assert "lenders" not in [t for t, _, _ in SchemaMapping.model_validate(COMPOSITE).index_expectations()]


# ---- derived lookup column with lender-conditional fallback (Kotak older batches) ---------
DERIVED = {
    "lookup": {"table": "dz", "primary_key": "id", "phone": [{"column": "ph"}],
               "derived": {"acct": {"column": "lan", "fallback": [{"column": "cid", "when": [{"column": "lender_id", "in": [6]}]}]}}},
    "loan": {"fields": {"loan_account_number": "acct"},
             "sources": [{"table": "cdr", "link": {"column": "code", "lookup_column": "code",
                                                   "also": [{"column": "account_id", "lookup_column": "acct"}]},
                          "order_by": {"column": "dt", "dir": "desc"}, "fields": {"bank_name": "bank"}}]},
    "sections": [{"key": "dialer_calls", "kind": "communications", "table": "cdr",
                  "link": {"column": "code", "lookup_column": "code", "also": [{"column": "account_id", "lookup_column": "acct"}]},
                  "fields": {"sent_at": "dt", "ucid": "ucid"}}],
}


@pytest.fixture()
def dds(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'd.db').as_posix()}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE dz (id INTEGER PRIMARY KEY, ph TEXT, lan TEXT, cid TEXT, code TEXT, lender_id INT)"))
        c.execute(text("CREATE TABLE cdr (code TEXT, account_id TEXT, dt TEXT, ucid TEXT, bank TEXT)"))
        c.execute(text("INSERT INTO dz VALUES (1,'9800000001',NULL,'KOT00000001','B1',6),"     # Kotak, old format
                       "(2,'9800000002','LN2','999','B1',6),"                                   # Kotak, new format
                       "(3,'9800000003',NULL,'OTH00000003','B1',9)"))                           # other lender
        c.execute(text("INSERT INTO cdr VALUES ('B1','KOT00000001','2026-01-02','U1',NULL),('B1','KOT00000001','2026-01-01','U0','Kotak TW'),"
                       "('B1','LN2','2026-01-03','U2','Kotak ARC'),('B1','OTH00000003','2026-01-04','U3','Other')"))
    src = MySQLDataSource(Settings(_env_file=None, app_secret_key="x" * 40), SchemaMapping.model_validate(DERIVED))
    src.db.engine = eng
    src._validated = True
    return src


def test_derived_account_key_falls_back_only_for_listed_lenders(dds):
    def calls(phone):
        c = dds.search(nq(phone), 25).customers[0]
        page = dds.section_rows("dialer_calls", [l.pks for l in c.loans], page=1, page_size=10, sort=None,
                                direction="desc", filter_field=None, filter_value=None)
        full = dds.load_customer([l.pks for l in c.loans])
        return c.loans[0].fields["loan_account_number"], sorted(r["ucid"] for r in page.rows), full.loans[0].fields.get("bank_name")
    assert calls("9800000001") == ("KOT00000001", ["U0", "U1"], "Kotak TW")  # newest NON-EMPTY bank_name
    assert calls("9800000002") == ("LN2", ["U2"], "Kotak ARC")
    assert calls("9800000003") == (None, [], None)  # lender 9: no fallback, so no guessed link


def test_derived_names_expand_to_physical_columns():
    m = SchemaMapping.model_validate(DERIVED)
    assert m.referenced_columns()["dz"] >= {"lan", "cid", "lender_id"} and "acct" not in m.referenced_columns()["dz"]


def test_sources_report_actual_table_and_column_per_value(dds):
    old = dds.load_customer([l.pks for l in dds.search(nq("9800000001"), 25).customers[0].loans]).loans[0]
    new = dds.load_customer([l.pks for l in dds.search(nq("9800000002"), 25).customers[0].loans]).loans[0]
    assert old.sources["loan_account_number"] == "dz.cid"   # Kotak fallback column, per value
    assert new.sources["loan_account_number"] == "dz.lan"
    assert old.sources["bank_name"] == "cdr.bank"           # joined from the calls table
    cols = {c.key: c.source for c in dds.sections()[0].columns}
    assert cols["ucid"] == "cdr.ucid" and cols["loan_account_number"] == "dz.lan / cid"
