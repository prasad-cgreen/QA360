"""Call-quality audits: questionnaire, scoring, storage, per-auditor isolation, Excel export."""
from __future__ import annotations

import io
import uuid
from datetime import datetime
from decimal import Decimal

import openpyxl
import pytest

from sqlalchemy import select

from app.db.appdb import QAAudit, QAAuditAnswer, User
from app.services import qa_form
from app.services.qa import today_india
from tests.conftest import _HASH, login

# Exactly as in Quality_Evaluation_Sheet.xlsx
SHEET = {
    "Opening": (16, [("Greeting", 3), ("Ask for the Customer/Contact Person/Right Party Contact", 3),
                     ("Introduce Self", 3), ("Introduce Company", 2), ("Call etiquette - call getting recorded", 2),
                     ("Stated purpose of the call", 3)]),
    "Collection Skills/Negotiation Skills": (37, [
        ("TC captured appropriate reason for delinquent account", 3), ("TC focus on first call resolution", 3),
        ("Appropriate probing", 4), ("Appropriate rebuttals", 4), ("Captured complete PTP/PU details", 4),
        ("Captured callback date/time", 4), ("Informed amount", 4), ("Pitched rollback/penal charges", 4),
        ("Payment modes explained", 4), ("Alternative number taken", 3)]),
    "Product & Process Knowledge": (16, [("Excellent product knowledge", 5), ("Correct & complete information", 4),
                                         ("System used effectively", 4), ("Dispute identified", 3)]),
    "Soft Skills/Bridging": (18, [("Used same language", 2), ("Proper salutation", 2), ("Polite/Courteous", 4),
                                  ("Acknowledged customer issue", 3), ("Effective listening", 4),
                                  ("Calling etiquette", 3)]),
    "Closing": (7, [("Call Summarization", 5), ("Appropriate Closing", 2)]),
    "Documentation": (6, [("Disposed call correctly", 3), ("Quality of trails captured", 3)]),
}


def all_answers(value: str = "Y", **overrides: str) -> dict[str, str]:
    return {k: overrides.get(k, value) for k in qa_form.QUESTION_KEYS}


# ---------------------------------------------------------------- form / scoring --
def test_form_matches_the_evaluation_sheet():
    assert [s.title for s in qa_form.SECTIONS] == list(SHEET)
    for sec in qa_form.SECTIONS:
        total, questions = SHEET[sec.title]
        assert sec.max_marks == total
        assert [(q.label, q.marks) for q in sec.questions] == questions
    assert qa_form.TOTAL_MARKS == 100


def test_example_proper_salutation_no_gives_98_percent():
    sc = qa_form.score(all_answers("Y", **{"soft_skills.proper_salutation": "N"}))
    assert (sc.obtained_marks, sc.percentage, sc.grade) == (98, Decimal("98.00"), "A+")
    soft = next(s for s in sc.sections if s.key == "soft_skills")
    assert (soft.obtained_marks, soft.max_marks) == (16, 18)


def test_na_scores_full_marks_and_n_scores_zero():
    assert qa_form.score(all_answers("NA")).obtained_marks == 100
    assert qa_form.score(all_answers("N")).obtained_marks == 0
    sc = qa_form.score(all_answers("N", **{k: "NA" for k in qa_form.QUESTION_KEYS if k.startswith("opening.")}))
    assert (sc.obtained_marks, sc.grade) == (16, "D")
    assert qa_form.score(all_answers("y")).obtained_marks == 100  # case-insensitive like UPPER(TRIM())
    assert qa_form.score(all_answers("N/A")).obtained_marks == 100


@pytest.mark.parametrize(("pct", "grade"), [("90", "A+"), ("89.99", "A"), ("80", "A"), ("70", "B"), ("60", "C"),
                                            ("59.99", "D"), ("0", "D")])
def test_grade_bands_match_the_sheet_formula(pct, grade):
    assert qa_form.grade_for(Decimal(pct) / 100) == grade


def test_incomplete_or_unknown_answers_are_rejected():
    a = all_answers()
    del a["closing.appropriate_closing"]
    with pytest.raises(ValueError, match="Appropriate Closing"):
        qa_form.score(a)
    with pytest.raises(ValueError):
        qa_form.score(all_answers("maybe"))
    with pytest.raises(ValueError, match="Unknown"):
        qa_form.score({**all_answers(), "opening.bogus": "Y"})


def test_fatal_call_scores_zero_out_of_100():
    sc = qa_form.score(all_answers("Y"), fatal=True)
    assert (sc.obtained_marks, sc.max_marks, sc.percentage, sc.grade) == (0, 100, Decimal("0.00"), "D")
    assert all(a.obtained_marks == 0 and a.answer == "Y" for a in sc.answers)  # answers kept, marks zeroed
    assert all(s.obtained_marks == 0 for s in sc.sections)
    assert qa_form.score(all_answers("Y"), fatal=False).obtained_marks == 100


def test_score_ranges():
    assert qa_form.SCORE_BANDS == ("9.0–10.0", "7.0–8.9", "5.0–6.9", "3.0–4.9", "1.0–2.9")
    assert qa_form.band_for("7.0 - 8.9") == "7.0–8.9" and qa_form.band_for("9.0–10.0") == "9.0–10.0"
    # legacy whole-number scores (audits before 2026-12-03) map to their range
    assert [qa_form.band_for(n) for n in (1, 2, 3, 5, 7, 8, 9, 10)] == [
        "1.0–2.9", "1.0–2.9", "3.0–4.9", "5.0–6.9", "7.0–8.9", "7.0–8.9", "9.0–10.0", "9.0–10.0"]
    assert qa_form.band_for(None) is None and qa_form.band_for("") is None
    for bad in (0, 11, "6.0–7.0", "high", True):
        with pytest.raises(ValueError):
            qa_form.band_for(bad)
    form = qa_form.form_json()
    assert form["score_bands"] == list(qa_form.SCORE_BANDS) and form["fatal_options"] == ["Non-Fatal", "Fatal"]


def test_tl_names_are_unique_and_normalized():
    assert len(qa_form.TL_NAMES) == 12
    assert qa_form.normalize_tl("  girish   BHARDA ") == "Girish Bharda"
    assert qa_form.normalize_tl("Snehal tupe") is None


# ------------------------------------------------------------------------ API --
@pytest.fixture()
def qa_client(client):
    db = client.app_state.container.appdb
    with db.session() as s:
        for name in ("qa1", "qa2"):
            s.add(User(username=name, display_name=f"Quality {name}", role="qa_auditor", password_hash=_HASH))
        s.commit()
    return client


def call_refs(client, loan="MOCK-LN-0001"):
    r = client.post("/api/search", json={"query": loan, "type": "loan"})
    ref = r.json()["results"][0]["ref"]
    ov = client.get(f"/api/customers/{ref}/overview").json()
    calls = client.get("/api/calls", params={"ref": ov["calls_ref"]})
    assert calls.status_code == 200, calls.text
    recs = calls.json()["recordings"]
    assert len(recs) >= 2
    return ov, recs


def body(call_ref=None, **kw):
    b = {"tl_name": "Girish Bharda", "answers": all_answers(), "summary": "Good opening, correct disposition.",
         "submission_id": str(uuid.uuid4())} | kw
    if call_ref:
        b["call_ref"] = call_ref
    return b


def test_full_audit_lifecycle(qa_client):
    c = qa_client
    login(c, "qa1")
    assert c.get("/api/qa/form").json()["total_marks"] == 100
    ov, recs = call_refs(c)
    rec = recs[0]

    ctx = c.get("/api/qa/context", params={"call_ref": rec["call_ref"]})
    assert ctx.status_code == 200, ctx.text
    info = ctx.json()
    call = info["call"]
    assert call["account_id"] == rec["fields"]["account_id"]
    assert call["process_name"] == rec["fields"]["campaign_name"]
    assert call["recording_url"] == rec["fields"]["recording_url"]
    assert call["customer_name"] == ov["customer"]["fields"]["name"]
    assert call["agent_source"] in ("apr_records", "cdr_outcomes")
    assert info["auditor"] == {"username": "qa1", "name": "Quality qa1"}
    assert info["existing"] is None

    sub = body(rec["call_ref"], answers=all_answers("Y", **{"soft_skills.proper_salutation": "N"}),
               intent_score=7, capability_score=8, actual_disposition="Call Back")
    r = c.post("/api/qa/audits", json=sub)
    assert r.status_code == 201, r.text
    audit = r.json()["audit"]
    assert (audit["percentage"], audit["grade"], audit["obtained_marks"]) == (98.0, "A+", 98)
    assert audit["answers"]["soft_skills.proper_salutation"] == "N"
    assert [s["obtained_marks"] for s in audit["sections"]] == [16, 37, 16, 16, 7, 6]
    assert audit["auditor_name"] == "Quality qa1" and audit["tl_name"] == "Girish Bharda"

    # double click: same submission → same audit, nothing new
    again = c.post("/api/qa/audits", json=sub)
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["audit"]["id"] == audit["id"]
    # a second, different audit of the same recording is refused
    dup = c.post("/api/qa/audits", json=body(rec["call_ref"]))
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "already_audited"
    # …but another recording of the same account is fine
    other = c.post("/api/qa/audits", json=body(recs[1]["call_ref"], tl_name=" umesh  salunkhe "))
    assert other.status_code == 201, other.text
    assert other.json()["audit"]["tl_name"] == "Umesh Salunkhe"

    # the context now shows the earlier audit (for editing)
    assert c.get("/api/qa/context", params={"call_ref": rec["call_ref"]}).json()["existing"]["id"] == audit["id"]

    lst = c.get("/api/qa/audits").json()
    assert lst["total"] == 2 and {a["id"] for a in lst["rows"]} == {audit["id"], other.json()["audit"]["id"]}

    upd = c.put(f"/api/qa/audits/{audit['id']}", json=body(answers=all_answers("NA"), tl_name="Darshan Kadam"))
    assert upd.status_code == 200, upd.text
    assert (upd.json()["audit"]["percentage"], upd.json()["audit"]["tl_name"]) == (100.0, "Darshan Kadam")

    assert c.delete(f"/api/qa/audits/{other.json()['audit']['id']}").status_code == 204
    assert c.get("/api/qa/audits").json()["total"] == 1


def test_an_audit_can_be_updated_only_once(qa_client):
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    sub = body(recs[0]["call_ref"], tl_name="Sampat Salve")
    a = c.post("/api/qa/audits", json=sub).json()["audit"]
    assert (a["status"], a["original_id"], a["update_count"], a["can_update"]) == ("Active", None, 0, True)

    first = c.put(f"/api/qa/audits/{a['id']}", json=body(tl_name="Darshan Kadam", answers=all_answers("NA")))
    assert first.status_code == 200, first.text
    u = first.json()["audit"]
    # the update is a NEW record pointing at the submitted one, and it is locked
    assert u["id"] != a["id"] and u["original_id"] == a["id"]
    assert (u["status"], u["update_count"], u["can_update"], u["tl_name"]) == ("Active", 1, False, "Darshan Kadam")
    assert (u["audit_date"], u["account_id"]) == (a["audit_date"], a["account_id"])
    assert datetime.fromisoformat(u["created_at"]) == datetime.fromisoformat(a["created_at"])  # first submitted

    # a second update is refused, whether sent to the new record or to the original
    for target in (u["id"], a["id"]):
        r = c.put(f"/api/qa/audits/{target}", json=body(tl_name="Kapil Ghag"))
        assert r.status_code in (404, 409), r.text
    assert c.put(f"/api/qa/audits/{u['id']}", json=body()).json()["error"]["code"] == "update_limit"

    # My Audits, the call's context and the export show only the updated record
    lst = c.get("/api/qa/audits").json()
    assert lst["total"] == 1 and [r["id"] for r in lst["rows"]] == [u["id"]]
    assert c.get(f"/api/qa/audits/{a['id']}").status_code == 404
    ctx = c.get("/api/qa/context", params={"call_ref": recs[0]["call_ref"]}).json()["existing"]
    assert (ctx["id"], ctx["can_update"]) == (u["id"], False)
    exp = c.get("/api/qa/export", params={"start": a["audit_date"], "end": a["audit_date"]})
    assert exp.headers["x-audit-count"] == "1"

    # …while the database keeps the submitted record, unchanged, as Edited, with its own answers
    with c.app_state.container.appdb.session() as s:
        orig = s.get(QAAudit, a["id"])
        assert (orig.status, orig.active_slot, orig.tl_name, float(orig.percentage)) == ("Edited", None, "Sampat Salve", 100.0)
        answers = {x.audit_id: x.answer for x in s.scalars(select(QAAuditAnswer).where(
            QAAuditAnswer.question_key == "opening.greeting"))}
        assert answers == {a["id"]: "Y", u["id"]: "NA"}

    # re-sending the first submission returns the current version, not a duplicate
    again = c.post("/api/qa/audits", json=sub)
    assert again.status_code == 200 and (again.json()["created"], again.json()["audit"]["id"]) == (False, u["id"])
    assert c.post("/api/qa/audits", json=body(recs[0]["call_ref"])).json()["error"]["code"] == "already_audited"

    # every new audit starts with its own single update
    b = c.post("/api/qa/audits", json=body(recs[1]["call_ref"])).json()["audit"]
    assert b["can_update"] is True
    b2 = c.put(f"/api/qa/audits/{b['id']}", json=body())
    assert b2.status_code == 200 and b2.json()["audit"]["can_update"] is False
    assert c.put(f"/api/qa/audits/{b2.json()['audit']['id']}", json=body()).status_code == 409

    # deleting the current version leaves the history; the call can then be audited afresh
    assert c.delete(f"/api/qa/audits/{u['id']}").status_code == 204
    assert c.post("/api/qa/audits", json=body(recs[0]["call_ref"])).status_code == 201
    with c.app_state.container.appdb.session() as s:
        assert s.get(QAAudit, a["id"]).status == "Edited"


def test_validation(qa_client):
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    ref = recs[0]["call_ref"]
    partial = all_answers()
    partial.pop("documentation.trails_quality")
    r = c.post("/api/qa/audits", json=body(ref, answers=partial))
    assert r.status_code == 400 and "Quality of trails captured" in r.json()["error"]["message"]
    assert c.post("/api/qa/audits", json=body(ref, tl_name="Someone Else")).status_code == 400
    assert c.post("/api/qa/audits", json=body(ref, summary="   ")).status_code == 400
    assert c.post("/api/qa/audits", json=body(ref, intent_score=11)).status_code == 400
    assert c.post("/api/qa/audits", json=body(ref, capability_score="4.0–6.0")).status_code == 400
    assert c.post("/api/qa/audits", json=body("not-a-ref")).status_code == 404
    assert c.get("/api/qa/audits").json()["total"] == 0


def test_auditors_only_see_their_own_audits(qa_client):
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    a1 = c.post("/api/qa/audits", json=body(recs[0]["call_ref"])).json()["audit"]["id"]
    qa1_ref = recs[0]["call_ref"]

    login(c, "qa2")
    assert c.get(f"/api/qa/audits/{a1}").status_code == 404
    assert c.put(f"/api/qa/audits/{a1}", json=body()).status_code == 404
    assert c.delete(f"/api/qa/audits/{a1}").status_code == 404
    assert c.get("/api/qa/audits").json()["total"] == 0
    assert c.get("/api/qa/context", params={"call_ref": qa1_ref}).status_code == 404  # refs are user-bound
    today = today_india().isoformat()
    exp = c.get("/api/qa/export", params={"start": today, "end": today})
    assert exp.status_code == 200 and exp.headers["x-audit-count"] == "0"
    wb = openpyxl.load_workbook(io.BytesIO(exp.content))
    assert wb.active.max_row == 2  # headers only
    # qa2 auditing the same recording is a separate audit of their own
    _, recs2 = call_refs(c)
    assert c.post("/api/qa/audits", json=body(recs2[0]["call_ref"])).status_code == 201

    login(c, "qa1")
    assert c.get("/api/qa/audits").json()["total"] == 1
    assert c.get(f"/api/qa/audits/{a1}").status_code == 200


def test_roles(qa_client):
    c = qa_client
    for user in ("agent1", "aud1"):
        login(c, user)
        assert c.get("/api/qa/form").status_code == 403
    login(c, "admin1")  # admins (e.g. the original QA account) audit too
    assert c.get("/api/qa/form").status_code == 200


def test_export_ai_disposition_column(qa_client):
    """AI Disposition comes from transcriptions.final_disposition at export time; a lookup failure leaves it empty."""
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    ds = c.app_state.container.ds
    rec = next((r for r in recs
                if (t := c.get("/api/calls/transcript", params={"call_ref": r["call_ref"]}).json())["final_disposition"]),
               None)
    assert rec is not None, "mock data should have a call with an AI disposition"
    assert c.post("/api/qa/audits", json=body(rec["call_ref"], answers=all_answers("Y"))).status_code in (200, 201)
    today = c.get("/api/qa/context", params={"call_ref": rec["call_ref"]}).json()["audit_date"]

    def ax5() -> object:
        r = c.get("/api/qa/export", params={"start": today, "end": today})
        assert r.status_code == 200
        return openpyxl.load_workbook(io.BytesIO(r.content)).active["AX5"].value

    assert ax5() == t["final_disposition"]
    original = ds.final_dispositions

    def boom(_calls):  # noqa: ANN001, ANN202
        raise ConnectionError("database unreachable")

    ds.final_dispositions = boom
    try:
        assert ax5() is None  # export still works, the column is just empty
    finally:
        ds.final_dispositions = original


def test_export_replicates_the_monthly_sheet(qa_client):
    c = qa_client
    login(c, "qa1")
    ov, recs = call_refs(c)
    c.post("/api/qa/audits", json=body(recs[0]["call_ref"], intent_score=7, capability_score=8,
                                       actual_disposition="Promise to pay",
                                       answers=all_answers("Y", **{"opening.greeting": "N",
                                                                   "collection.probing": "NA"})))
    today = c.get("/api/qa/context", params={"call_ref": recs[0]["call_ref"]}).json()["audit_date"]
    r = c.get("/api/qa/export", params={"start": today, "end": today})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
    assert r.headers["x-audit-count"] == "1"
    assert ".xlsx" in r.headers["content-disposition"]
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    assert ws.title == "Sheet1"
    # Customer Name, POS and TOS sit just before Call Recording
    assert [ws.cell(1, i).value for i in range(1, 14)] == [
        "E - Code ", "Agent Name", "QA Name ", "Call Date", "Audit Date", "LOAN ID ", "Prosess Name ", "TL NAME ",
        "Final Feedback", "Customer Name ", "POS Amount", "TOS Amount", "Call Recording "]
    assert ws["N1"].value.strip().startswith("Opening") and ws["AP1"].value.strip().startswith("Documentation")
    assert {"N1:S1", "T1:AC1", "AD1:AG1", "AH1:AM1", "AN1:AO1", "AP1:AQ1", "A1:A2", "J1:J2", "M1:M2"} <= {
        str(m) for m in ws.merged_cells.ranges}
    assert ws["N2"].value == "Greeting" and ws["AQ2"].value == "Quality of trails captured"
    assert ws["AR2"].value == "Fatal"
    assert [ws["AS2"].value, ws["AT2"].value, ws["AU2"].value, ws["AV2"].value] == [
        "Final Call Score", "Total Score", "%", "Grade"]
    # only "settlement amount" remains after the scores; the five columns after it are gone
    assert ws["BC1"].value == "Payment received" and ws["BC2"].value == "settlement amount"
    assert ws.max_column == 55  # BC
    headers = {str(ws.cell(2, i).value).strip() for i in range(1, ws.max_column + 1)}
    assert not headers & {"foreclosure amount.", "part-payment amount", "agent pitched the amount",
                          "agent pitched the amount during the call", "verify Loan ID"}
    # block: marks row 3, answers row 4, data row 5, blank row 6
    assert ws["N3"].value == 3 and ws["AD3"].value == 5 and ws["AS3"].value == "=SUM(N3:AQ3)"
    assert ws["AT3"].value == 100 and ws["AU3"].value == "=AT3/100" and ws["AV3"].value.startswith('=IF(AU3>=0.9')
    assert [ws["AW3"].value, ws["AX3"].value, ws["AY3"].value] == [
        "Agent Disposition", "AI Disposition", "Actual Disposition"]
    assert ws["AX3"].fill.fgColor.rgb.endswith("C1E5F5")  # blue, like the other disposition columns
    assert (ws["N4"].value, ws["O4"].value, ws["V4"].value) == ("N", "Y", "NA")
    assert ws["AR5"].value == "Non-Fatal"
    assert ws["N5"].value == '=IF(UPPER(TRIM($AR$5))="FATAL",0,IF(OR(UPPER(TRIM(N4))="Y",UPPER(TRIM(N4))="NA"),N3,0))'
    assert ws["AT5"].value == "=SUM(N5:AQ5)" and ws["AU5"].value == "=AT5/100"
    assert ws["AU5"].number_format == "0.00%"
    assert ws["AV5"].value.startswith('=IF(AU5>=0.9,"A+"')
    call = recs[0]["fields"]
    assert ws["B5"].value == call["connected_to_agent"] or ws["B5"].value
    assert ws["C5"].value == "Quality qa1" and ws["H5"].value == "Girish Bharda"
    assert ws["F5"].value == call["account_id"] and ws["G5"].value == call["campaign_name"]
    assert ws["M5"].value == call["recording_url"] and ws["M5"].hyperlink.target == call["recording_url"]
    assert ws["E5"].value.date().isoformat() == today
    # J-L: dossier customer name, POS (portfolio_outstanding → outstanding_balance), TOS (loan_amount → sanctioned)
    loan = next(l for l in ov["loans"] if l["fields"]["loan_account_number"] == call["account_id"])
    assert ws["J5"].value == ov["customer"]["fields"]["name"]
    assert Decimal(str(ws["K5"].value)) == Decimal(loan["fields"]["outstanding_balance"])
    assert Decimal(str(ws["L5"].value)) == Decimal(loan["fields"]["sanctioned_amount"])
    assert ws["K5"].number_format == ws["L5"].number_format == "#,##0.00"
    # AI Disposition (AW) = transcriptions.final_disposition of the audited call, as the transcript API reports it
    ai = c.get("/api/calls/transcript", params={"call_ref": recs[0]["call_ref"]}).json()["final_disposition"]
    assert ws["AX5"].value == ai
    # Actual Disposition, then Committed date, Intent and Capability score ranges (7 and 8 → "7.0–8.9")
    assert (ws["AY5"].value, ws["BA5"].value, ws["BB5"].value) == ("Promise to pay", "7.0 – 8.9", "7.0 – 8.9")
    assert ws["BC5"].value is None
    assert all(ws.cell(6, i).value is None for i in range(1, 60))
    # the score the sheet's formulas would compute equals the stored score
    marks = {ws.cell(3, i).value for i in range(14, 44)}
    assert marks <= {2, 3, 4, 5}
    got = sum(ws.cell(3, i).value for i in range(14, 44) if ws.cell(4, i).value in ("Y", "NA"))
    assert got == 97


def test_pos_tos_are_stored_with_the_audit(qa_client):
    """POS/TOS come from the dossier via the signed call link (never from the browser) and are stored."""
    c = qa_client
    login(c, "qa1")
    ov, recs = call_refs(c)
    rec = recs[0]
    loan = next(l for l in ov["loans"] if l["fields"]["loan_account_number"] == rec["fields"]["account_id"])
    call = c.get("/api/qa/context", params={"call_ref": rec["call_ref"]}).json()["call"]
    assert call["pos_amount"] == loan["fields"]["outstanding_balance"] is not None
    assert call["tos_amount"] == loan["fields"]["sanctioned_amount"] is not None
    sub = body(rec["call_ref"]) | {"pos_amount": "1.00", "tos_amount": "2.00"}  # ignored: not audit fields
    audit = c.post("/api/qa/audits", json=sub).json()["audit"]
    assert (audit["pos_amount"], audit["tos_amount"]) == (call["pos_amount"], call["tos_amount"])
    db = c.app_state.container.appdb
    from app.db.appdb import QAAudit
    with db.session() as s:
        row = s.get(QAAudit, audit["id"])
        assert str(row.pos_amount) == call["pos_amount"] and str(row.tos_amount) == call["tos_amount"]


def test_export_looks_up_pos_tos_for_older_audits(qa_client):
    """Audits saved before POS/TOS were recorded get them from the dossier at export; a failure leaves them empty."""
    c = qa_client
    login(c, "qa1")
    ov, recs = call_refs(c)
    audit = c.post("/api/qa/audits", json=body(recs[0]["call_ref"])).json()["audit"]
    from app.db.appdb import QAAudit
    db = c.app_state.container.appdb
    with db.session() as s:  # as an audit from before 2026-12-03
        row = s.get(QAAudit, audit["id"])
        row.pos_amount = row.tos_amount = None
        s.commit()
    loan = next(l for l in ov["loans"] if l["fields"]["loan_account_number"] == recs[0]["fields"]["account_id"])
    today = audit["audit_date"]

    def kl5() -> tuple:
        ws = openpyxl.load_workbook(io.BytesIO(c.get("/api/qa/export", params={"start": today, "end": today}).content)).active
        return ws["K5"].value, ws["L5"].value

    pos, tos = kl5()
    assert Decimal(str(pos)) == Decimal(loan["fields"]["outstanding_balance"])
    assert Decimal(str(tos)) == Decimal(loan["fields"]["sanctioned_amount"])
    ds = c.app_state.container.ds
    original = ds.search

    def boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise ConnectionError("database unreachable")

    ds.search = boom
    try:
        assert kl5() == (None, None)  # the export still works
    finally:
        ds.search = original


def test_fatal_audit_and_extra_fields_round_trip_to_the_export(qa_client):
    """Fatal → 0 / 100 everywhere (API, stored rows, sheet formulas); Committed date and the score ranges exported."""
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    sub = body(recs[0]["call_ref"], fatal=True, committed_date="2026-12-10", intent_score="9.0–10.0",
               capability_score="3.0-4.9", actual_disposition="Refused to pay")
    r = c.post("/api/qa/audits", json=sub)
    assert r.status_code == 201, r.text
    a = r.json()["audit"]
    assert (a["fatal"], a["obtained_marks"], a["percentage"], a["grade"]) == (True, 0, 0.0, "D")
    assert all(s["obtained_marks"] == 0 for s in a["sections"]) and a["answers"]["opening.greeting"] == "Y"
    assert (a["intent_score"], a["capability_score"], a["committed_date"]) == ("9.0–10.0", "3.0–4.9", "2026-12-10")
    assert c.get(f"/api/qa/audits/{a['id']}").json()["audit"]["fatal"] is True
    assert c.get("/api/qa/audits").json()["rows"][0]["fatal"] is True

    ws = openpyxl.load_workbook(io.BytesIO(c.get("/api/qa/export", params={
        "start": a["audit_date"], "end": a["audit_date"]}).content)).active
    assert ws["AR2"].value == "Fatal" and ws["AR5"].value == "Fatal"
    assert all(ws.cell(4, i).value == "Y" for i in range(14, 44))  # answers kept
    # what the sheet computes: every question formula sees "Fatal" in AR5 and gives 0 → Total 0, 0.00%, D
    assert all(ws.cell(5, i).value.startswith('=IF(UPPER(TRIM($AR$5))="FATAL",0,') for i in range(14, 44))
    assert (ws["AZ5"].value.date().isoformat(), ws["BA5"].value, ws["BB5"].value) == (
        "2026-12-10", "9.0 – 10.0", "3.0 – 4.9")  # spaced like the QA sheet
    assert ws["AY5"].value == "Refused to pay"

    # un-marking Fatal restores the normal score
    upd = c.put(f"/api/qa/audits/{a['id']}", json=body(fatal=False))
    assert (upd.json()["audit"]["fatal"], upd.json()["audit"]["percentage"]) == (False, 100.0)


def test_legacy_numeric_scores_show_as_ranges(qa_client):
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    aid = c.post("/api/qa/audits", json=body(recs[0]["call_ref"])).json()["audit"]["id"]
    from app.db.appdb import QAAudit
    db = c.app_state.container.appdb
    with db.session() as s:  # as saved before 2026-12-03: whole numbers, no ranges
        row = s.get(QAAudit, aid)
        row.intent_score, row.capability_score, row.intent_band, row.capability_band = 6, 10, None, None
        s.commit()
    a = c.get(f"/api/qa/audits/{aid}").json()["audit"]
    assert (a["intent_score"], a["capability_score"], a["fatal"]) == ("5.0–6.9", "9.0–10.0", False)
    ws = openpyxl.load_workbook(io.BytesIO(c.get("/api/qa/export", params={
        "start": a["audit_date"], "end": a["audit_date"]}).content)).active
    assert (ws["BA5"].value, ws["BB5"].value, ws["AR5"].value) == ("5.0 – 6.9", "9.0 – 10.0", "Non-Fatal")


def test_export_period_validation(qa_client):
    c = qa_client
    login(c, "qa1")
    assert c.get("/api/qa/export", params={"start": "2026-11-30", "end": "2026-11-01"}).status_code == 400
    assert c.get("/api/qa/export", params={"start": "2024-01-01", "end": "2026-11-30"}).status_code == 400
    assert c.get("/api/qa/export", params={"start": "2026-11-01"}).status_code == 422
