"""Call Details: recordings (cdr_outcomes) + transcripts (transcriptions)."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, text

from app.core.errors import ApiError
from app.datasource.base import format_duration, to_json_value
from app.datasource.calls_mysql import CallsRepo
from app.services.calls import CALL_COLUMNS, parse_period, valid_recording_url
from tests.conftest import login, superadmin_login


def search(client, q, t="auto"):
    return client.post("/api/search", json={"query": q, "type": t})


def overview_for(client, loan="MOCK-LN-0001"):
    r = search(client, loan, "loan")
    assert r.status_code == 200, r.text
    ref = r.json()["results"][0]["ref"]
    ov = client.get(f"/api/customers/{ref}/overview")
    assert ov.status_code == 200, ov.text
    return ov.json()


# ------------------------------------------------------------------ unit --
def test_valid_recording_url_rejects_placeholders():
    assert valid_recording_url("https://cgreen-x.s3-ap-south-1.amazonaws.com/a/b.mp3") is not None
    assert valid_recording_url(" https://console.acefone.in/file/recording?callId=x&token=y ") is not None
    for bad in (None, "", "-", "0", "9", "---", "ftp://x.com/a.mp3", "javascript:alert(1)", "https://nohost",
                "https://a.com/x y.mp3", 12345):
        assert valid_recording_url(bad) is None, bad


def test_parse_period():
    p = parse_period(None, "2026-02")
    assert (p.kind, p.date_from, p.date_to) == ("month", date(2026, 2, 1), date(2026, 2, 28))
    p = parse_period("2026-11-24", None)
    assert (p.kind, p.date_from, p.date_to) == ("date", date(2026, 11, 24), date(2026, 11, 24))
    assert parse_period(None, None).kind == "all"
    p = parse_period(None, None, "2026-11-01", "2026-11-30")
    assert (p.kind, p.date_from, p.date_to) == ("range", date(2026, 11, 1), date(2026, 11, 30))
    for args in ((None, None, "2026-11-30", "2026-11-01"), (None, None, "2026-11-01", None),
                 ("2026-11-02", None, "2026-11-01", "2026-11-30"), (None, None, "2026-11-01", "2026-13-01")):
        with pytest.raises(ApiError):
            parse_period(*args)
    for day, month in (("2026-02-30", None), ("24-11-2026", None), (None, "2026-13"), (None, "1999-01"),
                       ("2026-11-24", "2026-11")):
        with pytest.raises(ApiError):
            parse_period(day, month)


def test_in_period_is_by_call_day_and_rejects_outside_or_unknown():
    from datetime import datetime

    from app.services.calls import DATE_FILTER_COLUMN, in_period

    assert DATE_FILTER_COLUMN == "call_start_date"
    day = parse_period("2026-12-02", None)
    assert in_period(date(2026, 12, 2), day) and in_period("2026-12-02", day)
    assert in_period(datetime(2026, 12, 2, 23, 59, 59), day)
    assert not in_period(date(2026, 11, 30), day)  # a 30 Nov call (even if uploaded on 2 Dec) is not a 2 Dec call
    assert not in_period(date(2026, 12, 3), day)
    assert not in_period(None, day) and not in_period("garbage", day)
    assert in_period(None, parse_period(None, None))  # "All dates" keeps everything
    rng = parse_period(None, None, "2026-11-28", "2026-11-30")
    assert in_period(date(2026, 11, 28), rng) and in_period(date(2026, 11, 30), rng) and not in_period(date(2026, 12, 1), rng)


def test_calls_service_drops_rows_outside_period_even_if_source_returns_them():
    from datetime import datetime
    from types import SimpleNamespace

    from app.core.security import RefSigner
    from app.datasource.base import CallList
    from app.services.calls import CallsService, sign_calls_ref

    def row(i, called, uploaded):
        return {"id": i, "dossier_code": "D", "account_id": "ACC-1", "call_status": "Answered",
                "recording_url": f"https://rec.example.com/{i}.mp3", "call_start_date": called, "created_at": uploaded}

    class LeakySource:  # ignores the dates, as a faulty source might
        name = "mock"

        def calls(self, *_a):
            return CallList(rows=[row(1, date(2026, 12, 2), datetime(2026, 12, 2, 18, 0)),
                                  row(2, date(2026, 11, 30), datetime(2026, 12, 2, 14, 17))],  # the reported case
                            missing_columns=[], truncated=False)

    signer = RefSigner(b"k" * 32, 600)
    svc = CallsService(LeakySource(), signer, SimpleNamespace(calls_answered_only=False))  # type: ignore[arg-type]
    user = SimpleNamespace(id=7)
    body = svc.list_calls(user, sign_calls_ref(signer, 7, ["ACC-1"]), parse_period("2026-12-02", None))
    assert [r["fields"]["call_start_date"] for r in body["recordings"]] == ["2026-12-02"]
    assert body["summary"] == {"total_calls": 1, "answered": 1, "unanswered": 0, "recordings": 1,
                               "recordings_by_category": {"answered": 1, "unanswered": 0},
                               "calls_by_category": {"answered": 1, "unanswered": 0}}
    assert body["period"]["column"] == "cdr_outcomes.call_start_date"


@pytest.mark.parametrize("answered_only", [False, True])
def test_call_status_filter_is_configurable(answered_only):
    """CALLS_ANSWERED_ONLY=false (default): every call status with a recording is listed; true: Answered only."""
    from types import SimpleNamespace

    from app.core.config import Settings
    from app.core.security import RefSigner
    from app.datasource.base import CallList
    from app.services.calls import CallsService, sign_calls_ref

    assert Settings(_env_file=None, app_secret_key="x" * 40).calls_answered_only is False

    def row(i, status, rec=True):
        return {"id": i, "dossier_code": "D", "account_id": "ACC-1", "call_status": status,
                "recording_url": f"https://rec.example.com/{i}.mp3" if rec else None,
                "call_start_date": date(2026, 12, 2)}

    class Source:
        name = "mock"

        def calls(self, *_a):
            return CallList(rows=[row(1, "Answered"), row(2, "Unanswered"), row(3, "Missed", rec=False)],
                            missing_columns=[], truncated=False)

    signer = RefSigner(b"k" * 32, 600)
    svc = CallsService(Source(), signer, SimpleNamespace(calls_answered_only=answered_only))  # type: ignore[arg-type]
    body = svc.list_calls(SimpleNamespace(id=7), sign_calls_ref(signer, 7, ["ACC-1"]), parse_period(None, None))
    statuses = [r["fields"]["call_status"] for r in body["recordings"]]
    assert statuses == (["Answered"] if answered_only else ["Answered", "Unanswered"])  # no link → never listed
    # every recording is classified Answered / Unanswered by call_status (the UI's two groups)
    assert [r["category"] for r in body["recordings"]] == (["answered"] if answered_only else ["answered", "unanswered"])
    n_un = 0 if answered_only else 1
    assert body["summary"] == {"total_calls": 3, "answered": 1, "unanswered": 1, "recordings": len(statuses),
                               "recordings_by_category": {"answered": 1, "unanswered": n_un},
                               "calls_by_category": {"answered": 1, "unanswered": n_un}}
    assert body["unrecorded"] == []  # the Missed row has no link and isn't "Unanswered": listed nowhere
    assert body["answered_only"] is answered_only


def test_recordings_with_other_statuses_are_grouped_as_unanswered():
    """A recorded Missed / NULL-status call is not Answered, so it goes in the Unanswered group."""
    from types import SimpleNamespace

    from app.core.security import RefSigner
    from app.datasource.base import CallList
    from app.services.calls import CallsService, sign_calls_ref

    def row(i, status):
        return {"id": i, "dossier_code": "D", "account_id": "ACC-1", "call_status": status,
                "recording_url": f"https://rec.example.com/{i}.mp3", "call_start_date": date(2026, 12, 2)}

    class Source:
        name = "mock"

        def calls(self, *_a):
            return CallList(rows=[row(1, " answered "), row(2, "Missed"), row(3, None)], missing_columns=[],
                            truncated=False)

    signer = RefSigner(b"k" * 32, 600)
    svc = CallsService(Source(), signer, SimpleNamespace(calls_answered_only=False))  # type: ignore[arg-type]
    body = svc.list_calls(SimpleNamespace(id=7), sign_calls_ref(signer, 7, ["ACC-1"]), parse_period(None, None))
    assert [r["category"] for r in body["recordings"]] == ["answered", "unanswered", "unanswered"]
    # counts follow the literal statuses: only "Unanswered" rows count as unanswered calls
    assert (body["summary"]["answered"], body["summary"]["unanswered"]) == (1, 0)
    assert body["summary"]["recordings_by_category"] == {"answered": 1, "unanswered": 2}


def test_unanswered_calls_without_recording_are_listed_with_details():
    """Every Unanswered call is listed (unrecorded), re-uploaded copies merged; no recording → no audit, no agent."""
    from types import SimpleNamespace

    from app.core.errors import ApiError
    from app.core.security import RefSigner
    from app.datasource.base import CallList
    from app.services.calls import CallsService, sign_calls_ref
    from app.services.qa import QAService

    def row(i, status, t, url="0", emp="0", batch="B1"):
        return {"id": i, "dossier_code": batch, "account_id": "ACC-1", "call_status": status, "recording_url": url,
                "call_start_date": date(2026, 12, 2), "call_start_time": t, "employee_code": emp,
                "connected_to_agent": emp, "disposition_code": None}

    class Source:
        name = "mock"

        def calls(self, *_a):
            return CallList(rows=[
                row(1, "Answered", "16:03:19", url="https://rec.example.com/1.mp3", emp="CNTR0631"),
                row(2, "Unanswered", "15:00:00"),
                row(3, "Unanswered", "15:00:00", batch="B2"),  # same call re-uploaded under another batch
                row(4, "Unanswered", "11:00:00", url=None),
                row(5, None, "10:00:00", url=None),  # NULL status, no link: in neither group
            ], missing_columns=[], truncated=False)

    signer = RefSigner(b"k" * 32, 600)
    svc = CallsService(Source(), signer, SimpleNamespace(calls_answered_only=False))  # type: ignore[arg-type]
    user = SimpleNamespace(id=7)
    body = svc.list_calls(user, sign_calls_ref(signer, 7, ["ACC-1"]), parse_period(None, None))
    un = body["unrecorded"]
    assert [(u["fields"]["call_start_time"], u["copies"]) for u in un] == [("15:00:00", 2), ("11:00:00", 1)]
    assert all(u["category"] == "unanswered" and u["has_recording"] is False and u["fields"]["recording_url"] is None
               for u in un)
    assert len({u["key"] for u in un}) == 2 and body["recordings"][0]["key"] == "https://rec.example.com/1.mp3"
    assert body["recordings"][0]["has_recording"] is True
    assert body["summary"]["unanswered"] == 3  # rows, before merging copies
    assert body["summary"]["calls_by_category"] == {"answered": 1, "unanswered": 2}
    # agent "0" is the dialer's placeholder: no agent, so no APR lookup
    ap = svc.agent_performance(user, un[0]["call_ref"])
    assert ap["status"] == "no_agent" and ap["agent_id"] is None
    from app.services.calls import _agent_value
    assert [_agent_value(v) for v in ("0", "No", " no ", "-", None, "CNTR0631")] == [None] * 5 + ["CNTR0631"]
    # an unrecorded call can't be audited, with a clear reason
    qa = QAService.__new__(QAService)
    qa.signer = signer
    with pytest.raises(ApiError) as e:
        qa.call_facts(user, un[0]["call_ref"])
    assert e.value.code == "no_recording"


def test_time_columns_render_as_clock_text():
    assert format_duration(timedelta(hours=9, minutes=44, seconds=12)) == "09:44:12"
    assert format_duration(timedelta(seconds=33)) == "00:00:33"
    assert to_json_value(timedelta(hours=26)) == "26:00:00"
    assert format_duration(timedelta(seconds=-5)) == "-00:00:05"


# ------------------------------------------------------------------- API --
def test_overview_carries_calls_refs(client):
    login(client, "agent1")
    ov = overview_for(client)
    assert ov["calls_ref"]
    assert all(l["calls_ref"] for l in ov["loans"])


def test_calls_lists_calls_with_a_valid_recording(client):
    login(client, "agent1")
    ov = overview_for(client)
    r = client.get("/api/calls", params={"ref": ov["loans"][0]["calls_ref"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["period"]["kind"] == "all"
    assert [f["key"] for f in body["fields"]] == list(CALL_COLUMNS)
    s = body["summary"]
    assert s["total_calls"] >= s["answered"] >= s["recordings"] >= 1
    assert s["answered"] > s["recordings"]  # the mock "-" placeholder recording is filtered out
    for rec in body["recordings"]:
        f = rec["fields"]
        assert f["call_status"]  # every status is listed by default (CALLS_ANSWERED_ONLY=false)
        assert f["recording_url"].startswith("https://")
        assert f["account_id"] == "MOCK-LN-0001"
        assert len(f["call_start_time"]) == 8 and f["call_start_time"][2] == ":"  # TIME → "HH:MM:SS"
    called = [(rec["fields"]["call_start_date"], rec["fields"]["call_start_time"]) for rec in body["recordings"]]
    assert called == sorted(called, reverse=True)  # newest call first
    assert body["period"]["column"] == "cdr_outcomes.call_start_date"


def test_calls_period_filters(client):
    login(client, "agent1")
    ref = overview_for(client)["loans"][0]["calls_ref"]
    every = client.get("/api/calls", params={"ref": ref}).json()["recordings"]
    # a call uploaded weeks after it was made (mock: every 4th call) is listed under its call date
    late = next(r for r in every if r["fields"]["created_at"][:10] != r["fields"]["call_start_date"])
    late_day = client.get("/api/calls", params={"ref": ref, "date": late["fields"]["call_start_date"]}).json()
    assert late["fields"]["recording_url"] in [r["fields"]["recording_url"] for r in late_day["recordings"]]
    up_day = client.get("/api/calls", params={"ref": ref, "date": late["fields"]["created_at"][:10]}).json()
    assert late["fields"]["recording_url"] not in [r["fields"]["recording_url"] for r in up_day["recordings"]]
    day = every[0]["fields"]["call_start_date"]
    by_day = client.get("/api/calls", params={"ref": ref, "date": day}).json()
    assert by_day["recordings"] and all(r["fields"]["call_start_date"] == day for r in by_day["recordings"])
    by_month = client.get("/api/calls", params={"ref": ref, "month": day[:7]}).json()
    assert by_month["period"]["from"] == day[:7] + "-01"
    assert all(r["fields"]["call_start_date"].startswith(day[:7]) for r in by_month["recordings"])
    rng = client.get("/api/calls", params={"ref": ref, "start": day, "end": day}).json()
    assert rng["period"]["kind"] == "range" and rng["summary"] == by_day["summary"]
    empty = client.get("/api/calls", params={"ref": ref, "month": "2020-01"}).json()
    assert empty["summary"] == {"total_calls": 0, "answered": 0, "unanswered": 0, "recordings": 0,
                                "recordings_by_category": {"answered": 0, "unanswered": 0},
                                "calls_by_category": {"answered": 0, "unanswered": 0}}
    assert empty["recordings"] == []
    bad = client.get("/api/calls", params={"ref": ref, "date": "2026-02-30"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_query"
    both = client.get("/api/calls", params={"ref": ref, "date": day, "month": day[:7]})
    assert both.status_code == 400


def test_duplicate_rows_of_one_recording_are_merged(client):
    login(client, "agent1")
    ds = client.app_state.container.ds  # type: ignore[attr-defined]
    original = next(r for r in ds.call_rows if r["account_id"] == "MOCK-LN-0001" and str(r["recording_url"]).startswith("https"))
    copy = {**original, "id": original["id"] + 50000}  # same call re-uploaded under another batch
    ds.call_rows.append(copy)
    ref = overview_for(client)["loans"][0]["calls_ref"]
    recs = client.get("/api/calls", params={"ref": ref}).json()["recordings"]
    urls = [r["fields"]["recording_url"] for r in recs]
    assert len(urls) == len(set(urls))
    merged = next(r for r in recs if r["fields"]["recording_url"] == original["recording_url"])
    assert merged["copies"] == 2
    ds.call_rows.remove(copy)


def test_transcript_states(client):
    login(client, "agent1")
    ref = overview_for(client)["loans"][0]["calls_ref"]
    recs = client.get("/api/calls", params={"ref": ref}).json()["recordings"]
    seen = set()
    for rec in recs:
        t = client.get("/api/calls/transcript", params={"call_ref": rec["call_ref"]})
        assert t.status_code == 200, t.text
        body = t.json()
        seen.add(body["status"])
        assert body["available"] == bool(body["transcription"])
        if body["status"] == "complete":
            assert "mock collections call" in body["transcription"]
    assert "complete" in seen


def test_call_refs_are_bound_to_user_and_purpose(client):
    login(client, "agent1")
    ov = overview_for(client)
    rec = client.get("/api/calls", params={"ref": ov["calls_ref"]}).json()["recordings"][0]
    # a calls_ref is not a call_ref, and a customer ref is neither
    assert client.get("/api/calls/transcript", params={"call_ref": ov["calls_ref"]}).status_code == 404
    assert client.get("/api/calls", params={"ref": ov["ref"]}).status_code == 404
    assert client.get("/api/calls", params={"ref": "tampered"}).status_code == 404
    client.post("/api/auth/logout")
    login(client, "agent2")
    assert client.get("/api/calls", params={"ref": ov["calls_ref"]}).status_code == 404
    assert client.get("/api/calls/transcript", params={"call_ref": rec["call_ref"]}).status_code == 404


def test_calls_require_view_customer(client):
    login(client, "aud1")
    assert client.get("/api/calls", params={"ref": "x"}).status_code == 403
    assert client.get("/api/calls/transcript", params={"call_ref": "x"}).status_code == 403


def test_loan_search_falls_back_to_dialer_only_account(client):
    login(client, "agent1")
    r = search(client, "MOCK-CALLS-0001", "loan").json()
    assert r["results"] == []
    assert r["account_only"]["account_number"] == "MOCK-CALLS-0001"
    body = client.get("/api/calls", params={"ref": r["account_only"]["calls_ref"]}).json()
    assert body["accounts"] == ["MOCK-CALLS-0001"] and body["summary"]["total_calls"] > 0
    # a normal hit or a miss carries no fallback
    assert search(client, "MOCK-LN-0001", "loan").json()["account_only"] is None
    assert search(client, "NOPE-00000", "loan").json()["account_only"] is None


def test_calls_are_audited(client):
    login(client, "admin1")
    ref = overview_for(client)["loans"][0]["calls_ref"]
    rec = client.get("/api/calls", params={"ref": ref, "month": "2026-11"}).json()["recordings"][0]
    client.get("/api/calls/transcript", params={"call_ref": rec["call_ref"]})
    superadmin_login(client)
    rows = client.get("/api/superadmin/audit", params={"page_size": 10}).json()["rows"]
    actions = [r["action"] for r in rows]
    assert "view_calls" in actions and "view_transcript" in actions
    detail = next(r["detail"] for r in rows if r["action"] == "view_calls")
    assert "month 2026-11" in detail


# ------------------------------------------------------- SQL (real builder) --
@pytest.fixture()
def repo(tmp_path):
    """CallsRepo against SQLite. information_schema is MySQL-only, so `columns()` is pre-seeded."""
    eng = create_engine(f"sqlite:///{(tmp_path / 'calls.db').as_posix()}")
    present = [c for c in CALL_COLUMNS if c != "wrap_up_duration_dcold"]  # like the .46 server
    with eng.begin() as c:
        c.execute(text(f"CREATE TABLE cdr_outcomes (id INTEGER PRIMARY KEY, dossier_code TEXT, "
                       f"{', '.join(f'{x} TEXT' for x in present)})"))
        c.execute(text("CREATE TABLE transcriptions (id INTEGER PRIMARY KEY, dossier_code TEXT, cdr_case_id TEXT, "
                       "entity TEXT, status TEXT, transcription TEXT, final_disposition TEXT, updated_at TEXT)"))
        rows = [  # created_at: upload time, can be much later than the call (row 12)
            (10, "B1", "ACC1", "Answered", "2026-11-24", "09:44:12", "https://a.s3.amazonaws.com/1.mp3", "2026-11-24 23:10:00"),
            (11, "B1", "ACC1", "Unanswered", "2026-11-24", "10:00:00", None, "2026-11-25 00:05:00"),
            (12, "B1", "ACC1", "Answered", "2026-10-02", "11:00:00", "-", "2026-11-30 23:59:59"),
            (13, "B2", "ACC2", "Answered", "2026-11-25", "12:00:00", "https://a.s3.amazonaws.com/3.mp3", "2026-11-26 10:00:00"),
            (14, "B2", "OTHER", "Answered", "2026-11-24", "08:00:00", "https://a.s3.amazonaws.com/4.mp3", "2026-11-24 22:00:00"),
        ]
        for r in rows:
            c.execute(text("INSERT INTO cdr_outcomes (id, dossier_code, account_id, call_status, call_start_date, "
                           "call_start_time, recording_url, created_at) VALUES (:i, :b, :a, :s, :d, :t, :u, :k)"),
                      dict(zip("ibasdtuk", r)))
        c.execute(text("INSERT INTO transcriptions VALUES "
                       "(1, 'B1', '10', 'CDR', 'failed', NULL, NULL, '2026-11-24'),"
                       "(2, 'B1', '10', 'CDR', 'complete', 'Hello. Yes, speaking.', 'PTP', '2026-11-25'),"
                       "(3, 'B2', '13', 'IVR', 'complete', 'wrong entity', NULL, '2026-11-25'),"
                       "(4, 'B2', '13', 'CDR', 'pending', NULL, NULL, '2026-11-26'),"
                       "(5, 'B9', '14', 'CDR', 'complete', 'filed under another batch', NULL, '2026-11-26')"))
    sql_log: list[tuple[str, dict]] = []

    def select(sql, params=None):
        sql_log.append((sql, dict(params or {})))
        with eng.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(text(sql), params or {})]

    r = CallsRepo(select, "testdb")
    r._schema = (float("inf"), {"cdr_outcomes": {"id", "dossier_code", *present},
                                "transcriptions": {"id", "dossier_code", "cdr_case_id", "entity", "status",
                                                   "transcription", "final_disposition", "updated_at"}})
    r.sql_log = sql_log  # type: ignore[attr-defined]
    return r


def test_repo_calls_filter_by_account_and_call_date(repo):
    res = repo.calls(["ACC1", "ACC2"], None, None, 50)
    assert [r["id"] for r in res.rows] == [13, 11, 10, 12]  # newest call (date, then time) first
    assert res.missing_columns == ["wrap_up_duration_dcold"] and not res.truncated
    assert all("wrap_up_duration_dcold" not in r for r in res.rows)
    assert res.rows[0]["dossier_code"] == "B2"  # carried for the transcript lookup
    # month: the October call uploaded on 30 Nov does NOT count for November (filter is on call_start_date)
    res = repo.calls(["ACC1"], date(2026, 11, 1), date(2026, 11, 30), 50)
    assert [r["id"] for r in res.rows] == [11, 10]
    res = repo.calls(["ACC1"], date(2026, 10, 2), date(2026, 10, 2), 50)
    assert [r["id"] for r in res.rows] == [12]
    # single day: inclusive; row 11 was uploaded after midnight but called on the 24th
    res = repo.calls(["ACC1"], date(2026, 11, 24), date(2026, 11, 24), 50)
    assert [r["id"] for r in res.rows] == [11, 10]
    assert repo.calls(["ACC1"], date(2026, 11, 25), date(2026, 11, 25), 50).rows == []
    res = repo.calls(["ACC1", "ACC2"], None, None, 2)
    assert len(res.rows) == 2 and res.truncated
    assert repo.calls([], None, None, 10).rows == []


def test_repo_sql_is_parameterized(repo):
    repo.calls(["ACC1'; DROP TABLE x"], date(2026, 11, 1), date(2026, 11, 30), 5)
    sql, params = repo.sql_log[-1]
    assert "DROP" not in sql and "ACC1" not in sql and "ACC1'; DROP TABLE x" in params.values()
    assert "`call_start_date` >= :df AND `call_start_date` <= :dt" in sql
    assert "ORDER BY `call_start_date` DESC, `call_start_time` DESC, `created_at` DESC, `id` DESC" in sql
    repo.call_transcript([(10, "B1")])
    sql, params = repo.sql_log[-1]
    assert "`dossier_code` = :d0 AND `cdr_case_id` = :c0" in sql  # matches the (dossier_code, cdr_case_id) index
    assert params["c0"] == "10" and isinstance(params["c0"], str)  # varchar column → string bind (index use)


def test_repo_transcript_prefers_text_and_filters_entity(repo):
    t = repo.call_transcript([(10, "B1")])
    assert t.status == "complete" and t.transcription == "Hello. Yes, speaking." and t.final_disposition == "PTP"
    t = repo.call_transcript([(13, "B2")])  # only the IVR row has text; the CDR row is pending
    assert t.status == "pending" and t.transcription is None
    assert repo.call_transcript([(999, "B1")]) is None
    assert repo.call_transcript([]) is None


def test_repo_transcript_across_duplicate_rows(repo):
    # call 13 has no text, its duplicate 10 does → the text is found
    t = repo.call_transcript([(13, "B2"), (10, "B1")])
    assert t.transcription == "Hello. Yes, speaking."


def test_repo_transcript_fallback_by_case_id_only_when_indexed(repo):
    repo.case_id_indexed = True
    assert repo.call_transcript([(14, "B2")]).transcription == "filed under another batch"
    repo.case_id_indexed = False  # server without an index on cdr_case_id: never scan
    n = len(repo.sql_log)
    assert repo.call_transcript([(14, "B2")]) is None and len(repo.sql_log) == n + 1
    assert repo.call_transcript([(14, None)]).transcription == "filed under another batch"  # no code to narrow by


def test_repo_account_has_calls(repo):
    assert repo.account_has_calls("ACC2") and not repo.account_has_calls("NOPE")


def test_repo_refuses_when_required_columns_missing(repo):
    repo._schema = (float("inf"), {"cdr_outcomes": {"id", "account_id"}, "transcriptions": {"id"}})
    with pytest.raises(ApiError) as e:
        repo.calls(["ACC1"], None, None, 5)
    assert e.value.code == "calls_not_configured"
    with pytest.raises(ApiError) as e:
        repo.call_transcript([(10, "B1")])
    assert e.value.code == "transcripts_not_configured"


# ------------------------------------------------------------ agent performance (APR) --
def test_agent_performance_for_selected_call(client):
    login(client, "agent1")
    ref = overview_for(client)["loans"][0]["calls_ref"]
    recs = client.get("/api/calls", params={"ref": ref}).json()["recordings"]
    alpha = next((r for r in recs if r["fields"]["connected_to_agent"] == "Agent Alpha (mock)"), None)
    for rec in recs:
        body = client.get("/api/calls/agent-performance", params={"call_ref": rec["call_ref"]}).json()
        assert body["status"] == "found"
        assert body["agent_name"] == rec["fields"]["connected_to_agent"]
        assert body["date"] == rec["fields"]["call_start_date"]
        assert body["report"]["total_calls"] >= body["report"]["answered_calls"]
        assert len(body["report"]["total_talk_time"]) == 8  # TIME → "HH:MM:SS"
        assert [f["key"] for f in body["fields"]][:2] == ["total_calls", "answered_calls"]
    if alpha:
        body = client.get("/api/calls/agent-performance", params={"call_ref": alpha["call_ref"]}).json()
        assert body["report"]["total_calls"] > 0  # the row with calls is the report, never a sum
        assert body["other_sessions"] == [{"first_login_time": "09:39:00", "last_logout_time": "09:43:00",
                                           "total_login_duration": "00:04:00", "total_calls": 0}]
    bad = client.get("/api/calls/agent-performance", params={"call_ref": ref})  # a calls_ref is not a call_ref
    assert bad.status_code == 404


@pytest.fixture()
def apr_repo(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'apr.db').as_posix()}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE apr_uploads (id INTEGER PRIMARY KEY, file_name TEXT)"))
        c.execute(text("CREATE TABLE apr_records (id INTEGER PRIMARY KEY, apr_upload_id INT, agent_name TEXT, agent_id TEXT, "
                       "call_date TEXT, total_calls INT, answered_calls INT, total_login_duration TEXT)"))
        c.execute(text("INSERT INTO apr_uploads VALUES (2, 'APr 25th.xlsx')"))
        c.execute(text("INSERT INTO apr_records VALUES "
                       "(1, 2, 'Ajay Sasane', 'CNTR0587', '2026-11-25', 131, 122, '10:18:56'),"
                       "(2, 2, 'Ajay Sasane', 'CNTR0587', '2026-11-25', 0, 0, '1:27:42'),"
                       "(3, 2, 'Ajay Sasane', 'CNTR0587', '2026-11-26', 150, 148, '10:20:15'),"
                       "(4, 2, 'Same Name', 'CNTR0999', '2026-11-25', 90, 80, '9:00:00')"))

    def select(sql, params=None):
        with eng.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(text(sql), params or {})]

    r = CallsRepo(select, "testdb")
    r._schema = (float("inf"), {"cdr_outcomes": set(), "transcriptions": set(),
                                "apr_records": {"id", "apr_upload_id", "agent_name", "agent_id", "call_date", "total_calls",
                                                "answered_calls", "total_login_duration"},
                                "apr_uploads": {"id", "file_name"}})
    return r


def test_repo_apr_matches_agent_id_then_name(apr_repo):
    rows, by, missing = apr_repo.agent_performance("CNTR0587", "Ajay Sasane", date(2026, 11, 25))
    assert by == "agent_id" and [r["id"] for r in rows] == [1, 2] and rows[0]["upload_file"] == "APr 25th.xlsx"
    assert "total_talk_time" in missing and "total_calls" not in missing
    rows, by, _ = apr_repo.agent_performance(None, "Same Name", date(2026, 11, 25))
    assert by == "agent_name" and [r["id"] for r in rows] == [4]
    rows, by, _ = apr_repo.agent_performance("CNTR0587", None, date(2026, 11, 27))
    assert rows == [] and by is None
    rows, _, _ = apr_repo.agent_performance("x' OR '1'='1", None, date(2026, 11, 25))
    assert rows == []  # bound parameter, not SQL


def test_repo_apr_coverage_is_min_max_call_date(apr_repo):
    assert apr_repo.apr_coverage() == (date(2026, 11, 25), date(2026, 11, 26))


def test_agent_performance_not_found_reports_apr_coverage_and_found_reports_match_rule(client):
    login(client, "agent1")
    ds = client.app_state.container.ds  # type: ignore[attr-defined]
    ref = overview_for(client)["loans"][0]["calls_ref"]
    rec = client.get("/api/calls", params={"ref": ref}).json()["recordings"][0]
    found = client.get("/api/calls/agent-performance", params={"call_ref": rec["call_ref"]}).json()
    assert found["status"] == "found" and "call_date = cdr_outcomes.call_start_date" in found["match_source"]
    assert all(f["source"].startswith("apr_records.") for f in found["fields"])
    original = ds.agent_performance
    ds.agent_performance = lambda *_a: ([], None, [])  # no APR row for this agent-day
    try:
        body = client.get("/api/calls/agent-performance", params={"call_ref": rec["call_ref"]}).json()
    finally:
        ds.agent_performance = original
    lo, hi = ds.apr_coverage()
    assert body["status"] == "not_found"
    assert body["coverage"] == {"from": lo.isoformat(), "to": hi.isoformat()}
