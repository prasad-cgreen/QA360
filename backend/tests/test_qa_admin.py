"""QA Admin panel (/api/admin/*): only the QA head (role qa_admin AND listed in QA_ADMIN_EMPLOYEE_CODES)."""
from __future__ import annotations

import io
from datetime import datetime

import openpyxl
import pytest
from sqlalchemy import select

from app.db.appdb import AuditLog, User
from app.services.customer360_auth import C360Identity
from app.services.qa import today_india
from tests.conftest import _HASH, login
from tests.test_qa import all_answers, body, call_refs


@pytest.fixture()
def settings(settings):  # the conftest settings, with one QA head configured
    settings.qa_admin_employee_codes = " HEAD1 , other9 "
    return settings


@pytest.fixture()
def admin_client(client):
    with client.app_state.container.appdb.session() as s:
        for name, role in [("qa1", "qa_auditor"), ("qa2", "qa_auditor"), ("qa3", "qa_auditor"),
                           ("head1", "qa_admin"), ("fakehead", "qa_admin")]:
            s.add(User(username=name, display_name=f"Quality {name}", role=role, password_hash=_HASH))
        s.commit()
    return client


def _seed(c) -> dict[str, list[dict]]:  # noqa: ANN001
    """qa1: two audits (one of them later updated), qa2: one fatal audit, qa3: none."""
    out: dict[str, list[dict]] = {}
    login(c, "qa1")
    _, recs = call_refs(c)
    a = c.post("/api/qa/audits", json=body(recs[0]["call_ref"])).json()["audit"]
    b = c.post("/api/qa/audits", json=body(recs[1]["call_ref"],
                                           answers=all_answers("Y", **{"soft_skills.proper_salutation": "N"})))
    upd = c.put(f"/api/qa/audits/{a['id']}", json=body(answers=all_answers("NA"))).json()["audit"]
    out["qa1"] = [upd, b.json()["audit"]]
    login(c, "qa2")
    _, recs = call_refs(c)
    out["qa2"] = [c.post("/api/qa/audits", json=body(recs[0]["call_ref"], fatal=True)).json()["audit"]]
    return out


def _ids(c) -> dict[str, int]:  # noqa: ANN001
    with c.app_state.container.appdb.session() as s:
        return {u.username: u.id for u in s.scalars(select(User))}


def test_only_the_qa_head_can_open_the_admin_panel(admin_client):
    c = admin_client
    paths = ["/api/admin/auditors", "/api/admin/summary", "/api/admin/audits",
             "/api/admin/export?start=2026-12-01&end=2026-12-31"]
    for p in paths:  # not signed in
        assert c.get(p).status_code == 401, p
    for who in ("qa1", "admin1", "agent1", "fakehead"):  # auditor, other roles, qa_admin role but not on the list
        login(c, who)
        for p in paths:
            r = c.get(p)
            assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden", (who, p)
    with c.app_state.container.appdb.session() as s:
        denied = s.scalars(select(AuditLog).where(AuditLog.action == "access_denied")).all()
        assert {d.username for d in denied} == {"qa1", "admin1", "agent1", "fakehead"}
    login(c, "head1")
    assert all(c.get(p).status_code == 200 for p in paths)
    me = c.get("/api/auth/me").json()["user"]
    assert "qa_admin" in me["permissions"] and "qa_audit" in me["permissions"]  # still audits like everyone
    # a regular auditor's permissions don't include the panel
    login(c, "qa1")
    assert "qa_admin" not in c.get("/api/auth/me").json()["user"]["permissions"]


def test_taking_the_code_off_the_list_closes_the_panel_at_once(admin_client):
    c = admin_client
    login(c, "head1")
    assert c.get("/api/admin/summary").status_code == 200
    c.app_state.container.settings.qa_admin_employee_codes = "other9"
    assert c.get("/api/admin/summary").status_code == 403


def test_performance_dashboard_covers_every_auditor(admin_client):
    c = admin_client
    seeded = _seed(c)
    login(c, "head1")
    today = today_india().isoformat()
    s = c.get("/api/admin/summary", params={"start": today, "end": today}).json()
    assert (s["total"], s["fatal"], s["auditors_with_audits"]) == (3, 1, 2)
    by = {r["username"]: r for r in s["auditors"]}
    assert {"qa1", "qa2", "qa3", "head1", "fakehead"} <= set(by)  # every QA account, even without audits
    assert (by["qa1"]["audits"], by["qa1"]["average_percentage"]) == (2, 99.0)  # 100 (updated) + 98
    assert by["qa1"]["grades"] == {"A+": 2, "A": 0, "B": 0, "C": 0, "D": 0}
    assert (by["qa2"]["audits"], by["qa2"]["fatal"], by["qa2"]["grades"]["D"]) == (1, 1, 1)
    assert (by["qa3"]["audits"], by["qa3"]["average_percentage"], by["qa3"]["last_audit_date"]) == (0, None, None)
    order = [r["username"] for r in s["auditors"]]
    assert order[:3] == ["head1", "qa1", "qa2"]  # the QA head on top, then most audits first
    assert [r["username"] for r in s["auditors"] if r["is_head"]] == ["head1"]  # fakehead isn't on the list
    # other days: nothing
    assert c.get("/api/admin/summary", params={"start": "2026-01-01", "end": "2026-01-31"}).json()["total"] == 0

    # every auditor's audits, newest first; only the current version of the updated one
    lst = c.get("/api/admin/audits", params={"start": today, "end": today}).json()
    assert lst["total"] == 3
    assert {(r["auditor_username"], r["id"]) for r in lst["rows"]} == {
        ("qa1", seeded["qa1"][0]["id"]), ("qa1", seeded["qa1"][1]["id"]), ("qa2", seeded["qa2"][0]["id"])}
    assert all(r["status"] == "Active" for r in lst["rows"])
    one = c.get("/api/admin/audits", params={"auditor_id": _ids(c)["qa2"]}).json()
    assert [r["auditor_username"] for r in one["rows"]] == ["qa2"]
    with c.app_state.container.appdb.session() as db:
        assert db.scalars(select(AuditLog.detail).where(AuditLog.action == "admin_view")).all()


def test_downloads_reuse_the_audit_sheet_for_one_auditor_or_all(admin_client):
    c = admin_client
    _seed(c)
    login(c, "qa1")
    today = today_india().isoformat()
    own = c.get("/api/qa/export", params={"start": today, "end": today})
    login(c, "head1")
    ids = _ids(c)

    combined = c.get("/api/admin/export", params={"start": today, "end": today})
    assert combined.status_code == 200, combined.text
    assert combined.headers["x-audit-count"] == "3"
    assert "All-QA" in combined.headers["content-disposition"]
    ws = openpyxl.load_workbook(io.BytesIO(combined.content)).active
    qa_names = {ws.cell(r, 3).value for r in range(5, ws.max_row + 1, 4) if ws.cell(r, 3).value}
    assert qa_names == {"Quality qa1", "Quality qa2"}

    single = c.get("/api/admin/export", params={"start": today, "end": today, "auditor_id": ids["qa1"]})
    assert single.headers["x-audit-count"] == "2" and "qa1" in single.headers["content-disposition"]
    # exactly the sheet the auditor downloads for themselves: same layout, same cells
    mine, theirs = (openpyxl.load_workbook(io.BytesIO(x.content)).active for x in (own, single))
    assert mine.max_row == theirs.max_row and mine.max_column == theirs.max_column
    assert all(mine.cell(r, k).value == theirs.cell(r, k).value
               for r in range(1, mine.max_row + 1) for k in range(1, mine.max_column + 1))

    none = c.get("/api/admin/export", params={"start": today, "end": today, "auditor_id": ids["qa3"]})
    assert none.headers["x-audit-count"] == "0"
    assert c.get("/api/admin/export", params={"start": today, "end": today, "auditor_id": 99999}).status_code == 404
    assert c.get("/api/admin/export", params={"start": "2025-01-01", "end": "2026-12-31"}).status_code == 400
    with c.app_state.container.appdb.session() as db:
        details = db.scalars(select(AuditLog.detail).where(AuditLog.action == "admin_export")).all()
    assert any("all auditors" in d for d in details) and any("(qa1)" in d for d in details)


def test_the_head_signs_in_with_the_normal_employee_login(admin_client):
    """External (Customer360) sign-in: a listed employee code becomes qa_admin; others stay qa_auditor."""
    auth = admin_client.app_state.container.auth
    now = datetime.now()
    for code, role in [("HEAD1", "qa_admin"), ("NEW7", "qa_auditor"), ("head1", "qa_admin")]:
        ident = C360Identity(external_id=1, employee_code=code, name=f"Person {code}", user_type="quality_analyst")
        with auth.db.session() as ses:
            assert auth._provision_external(ident, now, ses).role == role, code
    # taken off the list: the next sign-in makes them an auditor again
    admin_client.app_state.container.settings.qa_admin_employee_codes = ""
    with auth.db.session() as ses:
        ident = C360Identity(external_id=1, employee_code="head1", name="Head", user_type="quality_analyst")
        assert auth._provision_external(ident, now, ses).role == "qa_auditor"
