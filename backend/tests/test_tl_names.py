"""TL names on the audit form: one shared list (c360_qa_tl_names) that auditors add to and remove from."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.errors import ApiError
from app.db.appdb import AuditLog, QATLName
from app.services import qa_form
from app.services.tl_names import clean_name
from tests.conftest import login
from tests.test_qa import body, call_refs, qa_client  # noqa: F401  (fixture)


def _names(c) -> list[str]:  # noqa: ANN001
    r = c.get("/api/qa/form")
    assert r.status_code == 200, r.text
    return r.json()["tl_names"]


def _rows(c) -> int:  # noqa: ANN001
    with c.app_state.container.appdb.session() as s:
        return s.scalar(select(func.count()).select_from(QATLName))


def test_the_list_starts_with_the_starting_names(qa_client):  # noqa: F811
    login(qa_client, "qa1")
    assert _names(qa_client) == sorted(qa_form.TL_NAMES, key=str.casefold)
    assert _names(qa_client) == sorted(qa_form.TL_NAMES, key=str.casefold)  # seeded once, not again
    assert _rows(qa_client) == len(qa_form.TL_NAMES)


def test_an_auditor_adds_a_tl_and_every_auditor_can_use_it(qa_client):  # noqa: F811
    c = qa_client
    login(c, "qa1")
    r = c.post("/api/qa/tl-names", json={"name": "  snehal   tupe "})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Snehal Tupe" and "Snehal Tupe" in r.json()["tl_names"]
    # the same name again (any case/spacing) is not a second entry
    again = c.post("/api/qa/tl-names", json={"name": "SNEHAL TUPE"})
    assert again.status_code == 200 and again.json()["added"] is False and again.json()["name"] == "Snehal Tupe"
    assert _rows(c) == len(qa_form.TL_NAMES) + 1
    with c.app_state.container.appdb.session() as s:
        [a] = s.scalars(select(AuditLog).where(AuditLog.action == "qa_tl_add")).all()
    assert a.username == "qa1" and "Snehal Tupe" in a.detail

    login(c, "qa2")  # shared: another auditor sees it and can submit with it
    assert "Snehal Tupe" in _names(c)
    _, recs = call_refs(c)
    sub = c.post("/api/qa/audits", json=body(recs[0]["call_ref"], tl_name="snehal tupe"))
    assert sub.status_code == 201, sub.text
    assert sub.json()["audit"]["tl_name"] == "Snehal Tupe"


def test_removing_a_tl_hides_it_but_old_audits_keep_it(qa_client):  # noqa: F811
    c = qa_client
    login(c, "qa1")
    _, recs = call_refs(c)
    audit = c.post("/api/qa/audits", json=body(recs[0]["call_ref"], tl_name="Girish Bharda")).json()["audit"]

    r = c.delete("/api/qa/tl-names", params={"name": "girish bharda"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Girish Bharda" and "Girish Bharda" not in _names(c)
    # a new audit can't pick it any more…
    assert c.post("/api/qa/audits", json=body(recs[1]["call_ref"], tl_name="Girish Bharda")).status_code == 400
    # …but the audit that already names it still opens and saves with it
    assert c.get(f"/api/qa/audits/{audit['id']}").json()["audit"]["tl_name"] == "Girish Bharda"
    upd = c.put(f"/api/qa/audits/{audit['id']}", json=body(tl_name="Girish Bharda", summary="Re-checked."))
    assert upd.status_code == 200, upd.text
    assert upd.json()["audit"]["tl_name"] == "Girish Bharda"
    # removing it again: not on the list
    assert c.delete("/api/qa/tl-names", params={"name": "Girish Bharda"}).status_code == 404
    # adding it again brings the same row back
    back = c.post("/api/qa/tl-names", json={"name": "Girish Bharda"})
    assert back.status_code == 201 and "Girish Bharda" in back.json()["tl_names"]
    assert _rows(c) == len(qa_form.TL_NAMES)
    with c.app_state.container.appdb.session() as s:
        assert [a.detail for a in s.scalars(select(AuditLog).where(AuditLog.action == "qa_tl_remove"))] == [
            "TL name removed: Girish Bharda"]


def test_the_last_tl_cannot_be_removed(qa_client):  # noqa: F811
    c = qa_client
    login(c, "qa1")
    names = _names(c)
    for n in names[:-1]:
        assert c.delete("/api/qa/tl-names", params={"name": n}).status_code == 200
    r = c.delete("/api/qa/tl-names", params={"name": names[-1]})
    assert r.status_code == 400 and "at least one" in r.json()["error"]["message"]
    assert _names(c) == [names[-1]]


@pytest.mark.parametrize("bad", ["a", "   ", "1234", "Rahul 2", "<script>", "x" * 65, "Ann--Lee", "Rahul_K"])
def test_names_that_are_not_names_are_refused(qa_client, bad):  # noqa: F811
    login(qa_client, "qa1")
    before = _names(qa_client)
    r = qa_client.post("/api/qa/tl-names", json={"name": bad})
    assert r.status_code in (400, 422), r.text
    assert _names(qa_client) == before and _rows(qa_client) == len(qa_form.TL_NAMES)


def test_name_cleanup():
    assert clean_name("umesh  salunkhe") == "Umesh Salunkhe"
    assert clean_name("D'SOUZA") == "D'Souza"
    assert clean_name("A. Patil") == "A. Patil"
    assert clean_name("mary-ann McKenzie") == "Mary-ann McKenzie"  # mixed case: kept as typed (first letter up)
    with pytest.raises(ApiError):
        clean_name("R2D2")


def test_tl_names_need_an_auditor(client):
    assert client.post("/api/qa/tl-names", json={"name": "Snehal Tupe"}).status_code == 401
    assert client.delete("/api/qa/tl-names", params={"name": "Akash Hiwale"}).status_code == 401
