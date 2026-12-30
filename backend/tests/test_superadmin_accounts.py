"""Super Admin portal: account management (/api/superadmin/users*) and the read-only QA audits (/api/superadmin/qa/*)."""
from __future__ import annotations

import io
from datetime import datetime

import openpyxl
import pytest
from sqlalchemy import select

from app.core.errors import ApiError, DataSourceUnavailable
from app.db.appdb import AuditLog, QAAdminGrant, User
from app.services.accounts import AccountsService
from app.services.customer360_auth import C360Identity
from tests.conftest import _HASH, PASSWORD, login, superadmin_login
from tests.test_external_auth import QA_PASSWORD, _laravel_hash, _reader, _service, _users_table
from tests.test_qa import body, call_refs

NEW_PW = "Brand-New-Secret-42"


@pytest.fixture()
def settings(settings):
    settings.qa_admin_employee_codes = "head1"  # the QA head set in the server settings
    return settings


@pytest.fixture()
def c(client):
    with client.app_state.container.appdb.session() as s:
        for name, role in [("qa1", "qa_auditor"), ("qa2", "qa_auditor"), ("head1", "qa_admin")]:
            s.add(User(username=name, display_name=f"Quality {name}", role=role, password_hash=_HASH))
        s.commit()
    return client


def _ids(c) -> dict[str, int]:  # noqa: ANN001
    with c.app_state.container.appdb.session() as s:
        return {u.username: u.id for u in s.scalars(select(User))}


def _log(c, action: str) -> list[AuditLog]:  # noqa: ANN001
    with c.app_state.container.appdb.session() as s:
        return list(s.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def test_only_a_super_admin_can_manage_accounts(c):
    ids = _ids(c)
    calls = [("get", "/api/superadmin/users", None), ("patch", f"/api/superadmin/users/{ids['qa1']}", {"is_active": False}),
             ("post", f"/api/superadmin/users/{ids['qa1']}/unlock", None),
             ("post", f"/api/superadmin/users/{ids['root1']}/password", {"password": NEW_PW}),
             ("post", "/api/superadmin/users", {"username": "root2", "display_name": "Root Two", "password": NEW_PW}),
             ("get", "/api/superadmin/qa/summary", None), ("get", "/api/superadmin/qa/audits", None),
             ("get", "/api/superadmin/qa/export?start=2026-12-01&end=2026-12-31", None)]
    for method, path, payload in calls:  # nobody signed in
        assert getattr(c, method)(path, **({"json": payload} if payload else {})).status_code == 401, path
    login(c, "head1")  # a regular session (even the QA head's) never opens the portal
    for method, path, payload in calls:
        assert getattr(c, method)(path, **({"json": payload} if payload else {})).status_code == 401, path
    with c.app_state.container.appdb.session() as s:
        assert s.get(User, ids["qa1"]).is_active  # nothing changed


def test_users_list_shows_status_and_qa_admin_access(c):
    superadmin_login(c)
    users = {u["username"]: u for u in c.get("/api/superadmin/users").json()["users"]}
    assert {"qa1", "head1", "root1"} <= set(users)
    assert users["head1"]["qa_admin"] and users["head1"]["qa_admin_source"] == "settings"
    assert not users["qa1"]["qa_admin"] and users["qa1"]["qa_admin_source"] is None
    assert users["root1"]["qa_admin"] is False and users["root1"]["open_sessions"] == 1  # this portal session
    assert users["qa1"]["kind"] == "local" and users["qa1"]["locked"] is False
    assert "password_hash" not in users["qa1"]


def test_deactivating_signs_out_at_once_and_blocks_sign_in(c):
    ids = _ids(c)
    login(c, "qa1")
    assert c.get("/api/auth/me").status_code == 200
    superadmin_login(c)
    r = c.patch(f"/api/superadmin/users/{ids['qa1']}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["user"]["is_active"] is False and r.json()["user"]["open_sessions"] == 0
    assert c.get("/api/auth/me").status_code == 401  # the open session ended
    assert c.post("/api/auth/login", json={"username": "qa1", "password": PASSWORD}).status_code == 401
    assert c.patch(f"/api/superadmin/users/{ids['qa1']}", json={"is_active": True}).status_code == 200
    login(c, "qa1")  # back in
    logs = _log(c, "user_status")
    assert [entry.detail for entry in logs] == ["deactivated qa1 (Super Admin portal)", "reactivated qa1 (Super Admin portal)"]
    assert all(entry.username == "root1" for entry in logs)


def test_a_deactivated_customer360_auditor_stays_out(tmp_path):
    """Deactivated in the portal: the right Customer360 password doesn't reopen the account (it used to)."""
    auth = _service(tmp_path)
    user = auth.authenticate("CNTR0688", QA_PASSWORD, portal="app")
    with auth.db.session() as s:
        s.add(User(username="boss", display_name="Boss", role="super_admin", password_hash=_HASH))
        s.commit()
        boss = s.scalar(select(User).where(User.username == "boss"))
    AccountsService(auth.db, auth.s, auth).set_active(boss, user.id, False)
    with pytest.raises(ApiError) as e:
        auth.authenticate("CNTR0688", QA_PASSWORD, portal="app")
    assert e.value.status == 403 and e.value.code == "account_disabled"
    with pytest.raises(ApiError) as e:  # a wrong password still just says "incorrect"
        auth.authenticate("CNTR0688", "wrong-password", portal="app")
    assert e.value.code == "invalid_credentials"
    AccountsService(auth.db, auth.s, auth).set_active(boss, user.id, True)
    assert auth.authenticate("CNTR0688", QA_PASSWORD, portal="app").is_active


def test_super_admins_cannot_lock_themselves_out(c):
    ids = _ids(c)
    superadmin_login(c)
    r = c.patch(f"/api/superadmin/users/{ids['root1']}", json={"is_active": False})
    assert r.status_code == 400 and r.json()["error"]["code"] == "cannot_deactivate_self"
    assert c.post("/api/superadmin/users", json={"username": "root2", "display_name": "Root Two",
                                                 "password": NEW_PW}).status_code == 201
    root2 = _ids(c)["root2"]
    assert c.patch(f"/api/superadmin/users/{root2}", json={"is_active": False}).status_code == 200
    # root1 is now the only active Super Admin: root2 can't take root1 down either
    with c.app_state.container.appdb.session() as s:
        s.get(User, root2).is_active = True
        s.get(User, ids["root1"]).is_active = False
        s.commit()
    r = c.post("/api/superadmin/auth/login", json={"username": "root2", "password": NEW_PW})
    assert r.status_code == 200
    r = c.patch(f"/api/superadmin/users/{root2}", json={"is_active": False})
    assert r.json()["error"]["code"] == "cannot_deactivate_self"
    acc = AccountsService(c.app_state.container.appdb, c.app_state.container.settings, c.app_state.container.auth)
    with c.app_state.container.appdb.session() as s:
        s.get(User, root2).is_active = True
        s.commit()
        other = s.get(User, ids["admin1"])
    with pytest.raises(ApiError) as e:
        acc.set_active(other, root2, False)
    assert e.value.code == "last_super_admin"


def test_qa_admin_panel_can_be_given_and_taken_from_the_portal(c):
    ids = _ids(c)
    login(c, "qa1")
    assert c.get("/api/admin/summary").status_code == 403
    superadmin_login(c)
    r = c.patch(f"/api/superadmin/users/{ids['qa1']}", json={"qa_admin": True})
    u = r.json()["user"]
    assert r.status_code == 200 and u["role"] == "qa_admin" and u["qa_admin_source"] == "portal"
    # the open session gets the panel without signing in again
    me = c.get("/api/auth/me").json()["user"]
    assert me["role"] == "qa_admin" and "qa_admin" in me["permissions"]
    heads = {a["username"]: a["is_head"] for a in c.get("/api/admin/summary").json()["auditors"]}
    assert heads["qa1"] and heads["head1"] and not heads["qa2"]
    with c.app_state.container.appdb.session() as s:
        g = s.get(QAAdminGrant, "qa1")
        assert g is not None and g.granted_by == "root1"
    # taken away: closed at once
    r = c.patch(f"/api/superadmin/users/{ids['qa1']}", json={"qa_admin": False})
    assert r.json()["user"]["role"] == "qa_auditor" and r.json()["user"]["qa_admin"] is False
    assert c.get("/api/admin/summary").status_code == 403
    # the head from the server settings can't be removed here; a Super Admin account can't get the panel
    r = c.patch(f"/api/superadmin/users/{ids['head1']}", json={"qa_admin": False})
    assert r.status_code == 409 and r.json()["error"]["code"] == "set_in_settings"
    r = c.patch(f"/api/superadmin/users/{ids['root1']}", json={"qa_admin": True})
    assert r.status_code == 400 and r.json()["error"]["code"] == "not_a_qa_account"
    assert c.patch(f"/api/superadmin/users/{ids['qa1']}", json={}).status_code == 400  # nothing to change
    assert [e.detail for e in _log(c, "user_role")] == [
        "QA Admin panel given to qa1 (Super Admin portal)", "QA Admin panel taken from qa1 (Super Admin portal)"]


def test_a_granted_qa_admin_keeps_the_panel_at_the_next_employee_sign_in(c):
    auth = c.app_state.container.auth
    superadmin_login(c)
    ident = C360Identity(external_id=7, employee_code="MTL0275", name="Sakshi", user_type="quality_analyst")
    with auth.db.session() as ses:
        new_id = auth._provision_external(ident, datetime.now(), ses).id
    assert c.patch(f"/api/superadmin/users/{new_id}", json={"qa_admin": True}).status_code == 200
    with auth.db.session() as ses:
        assert auth._provision_external(ident, datetime.now(), ses).role == "qa_admin"
    assert c.patch(f"/api/superadmin/users/{new_id}", json={"qa_admin": False}).status_code == 200
    with auth.db.session() as ses:
        assert auth._provision_external(ident, datetime.now(), ses).role == "qa_auditor"


def test_super_admin_accounts_and_passwords(c):
    superadmin_login(c)
    bad = [({"username": "x", "display_name": "X", "password": NEW_PW}, "invalid_username"),
           ({"username": "Root Two", "display_name": "X", "password": NEW_PW}, "invalid_username"),
           ({"username": "root2", "display_name": "Root Two", "password": "short"}, "weak_password"),
           ({"username": "qa1", "display_name": "Taken", "password": NEW_PW}, "username_taken")]
    for payload, code in bad:
        r = c.post("/api/superadmin/users", json=payload)
        assert r.status_code in (400, 409) and r.json()["error"]["code"] == code, payload
    r = c.post("/api/superadmin/users", json={"username": "Root2", "display_name": " Root  Two ", "password": NEW_PW})
    assert r.status_code == 201
    u = r.json()["user"]
    assert (u["username"], u["display_name"], u["role"], u["kind"]) == ("root2", "Root Two", "super_admin", "local")
    assert c.post("/api/superadmin/auth/login", json={"username": "root2", "password": NEW_PW}).status_code == 200
    # a new Super Admin is for the portal only, never the regular app
    assert c.post("/api/auth/login", json={"username": "root2", "password": NEW_PW}).status_code == 403

    # reset another Super Admin's password: their sessions end, the new password works, the old one doesn't
    _fresh_limits(c)
    superadmin_login(c)  # root1 again
    ids = _ids(c)
    assert _users(c)["root2"]["open_sessions"] == 1
    r = c.post(f"/api/superadmin/users/{ids['root2']}/password", json={"password": "Another-Secret-77"})
    assert r.status_code == 200 and r.json()["user"]["open_sessions"] == 0
    assert c.post("/api/superadmin/auth/login", json={"username": "root2", "password": NEW_PW}).status_code == 401
    assert c.post("/api/superadmin/auth/login", json={"username": "root2", "password": "Another-Secret-77"}).status_code == 200
    _fresh_limits(c)
    superadmin_login(c)
    r = c.post(f"/api/superadmin/users/{ids['root2']}/password", json={"password": "weak"})
    assert r.json()["error"]["code"] == "weak_password"
    # Customer360 accounts keep their Customer360 password
    with c.app_state.container.appdb.session() as s:
        s.get(User, ids["qa2"]).password_hash = "external:customer360"
        s.commit()
    r = c.post(f"/api/superadmin/users/{ids['qa2']}/password", json={"password": NEW_PW})
    assert r.status_code == 400 and r.json()["error"]["code"] == "customer360_account"
    assert [e.action for e in _log(c, "user_create")] == ["user_create"]
    assert len(_log(c, "user_password")) == 1  # the refused attempts aren't recorded as changes


def _with_customer360(c, extra: list[dict] | None = None) -> None:  # noqa: ANN001
    """Point the app's sign-in at a fake Customer360 users table (what the deployed server does)."""
    c.app_state.container.auth.c360_reader = _reader(_users_table() + (extra or []))


NEW_HEAD = {"id": 77, "name": "Neha Desai", "employee_code": "MTL0999", "alias": None, "ozonetel_agent_id": None,
            "password": _laravel_hash("Neha#2026x"), "user_type": "quality_analyst", "is_active": 1, "is_deleted": 0}


def test_super_admin_adds_a_new_qa_auditor_by_employee_code(c):
    _with_customer360(c, [NEW_HEAD])
    superadmin_login(c)
    look = lambda code: c.get("/api/superadmin/users/lookup", params={"code": code})  # noqa: E731
    r = look("cntr0688")
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["name"], r.json()["employee_code"]) == ("ready", "Supriya Bhargude", "CNTR0688")
    assert "password" not in r.json()
    assert look("CNTR0100").json()["status"] == "not_qa"  # a field agent can't sign in to QA360
    assert look("CNTR0200").json()["status"] == "inactive"  # deleted in Customer360
    assert look("NOPE0001").json()["status"] == "not_found"
    assert look("bad code!").json()["error"]["code"] == "invalid_code"

    r = c.post("/api/superadmin/users/auditors", json={"employee_code": " cntr0688 "})
    assert r.status_code == 201
    u = r.json()["user"]
    assert (u["username"], u["display_name"], u["role"], u["kind"], u["is_active"], u["last_login_at"]) == \
        ("cntr0688", "Supriya Bhargude", "qa_auditor", "customer360", True, None)
    assert look("CNTR0688").json()["status"] == "registered"
    refused = [({"employee_code": "CNTR0688"}, 409, "already_registered"),
               ({"employee_code": "CNTR0100"}, 400, "c360_not_qa"),
               ({"employee_code": "CNTR0200"}, 400, "c360_inactive"),
               ({"employee_code": "NOPE0001"}, 404, "c360_not_found"),
               ({"employee_code": "MTL0999", "role": "super_admin"}, 400, "invalid_role")]
    for payload, status, code in refused:
        r = c.post("/api/superadmin/users/auditors", json=payload)
        assert (r.status_code, r.json()["error"]["code"]) == (status, code), payload

    r = c.post("/api/superadmin/users/auditors", json={"employee_code": "MTL0999", "role": "qa_admin"})
    assert r.status_code == 201
    assert (r.json()["user"]["role"], r.json()["user"]["qa_admin_source"]) == ("qa_admin", "portal")
    with c.app_state.container.appdb.session() as s:
        assert s.get(QAAdminGrant, "mtl0999").granted_by == "root1"
    assert [e.detail for e in _log(c, "user_create")] == [
        "added cntr0688 (Supriya Bhargude) as QA Auditor (Super Admin portal)",
        "added mtl0999 (Neha Desai) as QA Admin (Super Admin portal)"]

    # They sign in with their own Customer360 password, into the account that was added (no second one)
    ids = _ids(c)
    r = c.post("/api/auth/login", json={"username": "CNTR0688", "password": QA_PASSWORD})
    assert r.status_code == 200 and r.json()["user"]["role"] == "qa_auditor"
    assert c.get("/api/admin/summary").status_code == 403
    r = c.post("/api/auth/login", json={"username": "MTL0999", "password": "Neha#2026x"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "qa_admin"
    assert c.get("/api/admin/summary").status_code == 200
    assert _ids(c) == ids  # same accounts, none duplicated
    assert c.post("/api/auth/login", json={"username": "MTL0999", "password": "wrong-pass-1"}).status_code == 401


def test_adding_auditors_needs_customer360(c):
    superadmin_login(c)  # this test server has no Customer360 connection
    r = c.get("/api/superadmin/users/lookup", params={"code": "CNTR0688"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "customer360_off"
    r = c.post("/api/superadmin/users/auditors", json={"employee_code": "CNTR0688"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "customer360_off"

    def dead(sql, params=None):  # noqa: ANN001
        raise DataSourceUnavailable("tunnel down")
    c.app_state.container.auth.c360_reader = dead
    assert c.get("/api/superadmin/users/lookup", params={"code": "CNTR0688"}).status_code == 503
    r = c.post("/api/superadmin/users/auditors", json={"employee_code": "CNTR0688"})
    assert r.status_code == 503 and "cntr0688" not in _ids(c)
    c.cookies.clear()
    assert c.get("/api/superadmin/users/lookup", params={"code": "CNTR0688"}).status_code == 401


def _fresh_limits(c) -> None:  # noqa: ANN001
    """This test signs in to the portal more often than its per-IP limit (5 a minute) allows."""
    c.app_state.container.limiter._hits.clear()


def _users(c) -> dict[str, dict]:  # noqa: ANN001
    return {u["username"]: u for u in c.get("/api/superadmin/users").json()["users"]}


def test_unlock(c):
    ids = _ids(c)
    for _ in range(5):
        c.post("/api/auth/login", json={"username": "qa1", "password": "wrong-password-1"})
    superadmin_login(c)
    assert _users(c)["qa1"]["locked"] is True
    r = c.post(f"/api/superadmin/users/{ids['qa1']}/unlock")
    assert r.status_code == 200 and r.json()["user"]["locked"] is False
    c.app_state.container.limiter.clear("login:app:qa1")
    with c.app_state.container.appdb.session() as s:
        assert s.get(User, ids["qa1"]).locked_until is None
    assert c.post("/api/superadmin/users/999999/unlock").status_code == 404


def test_super_admin_sees_every_auditors_audits_and_downloads_them(c):
    login(c, "qa1")
    _, recs = call_refs(c)
    c.post("/api/qa/audits", json=body(recs[0]["call_ref"]))
    c.post("/api/qa/audits", json=body(recs[1]["call_ref"], fatal=True))
    login(c, "qa2")
    _, recs = call_refs(c)
    c.post("/api/qa/audits", json=body(recs[0]["call_ref"]))
    ids = _ids(c)

    superadmin_login(c)
    s = c.get("/api/superadmin/qa/summary").json()
    by = {a["username"]: a for a in s["auditors"]}
    assert (s["total"], s["fatal"], by["qa1"]["audits"], by["qa2"]["audits"]) == (3, 1, 2, 1)
    assert s["auditors"][0]["username"] == "head1"  # the QA head first, as in the QA Admin panel
    rows = c.get("/api/superadmin/qa/audits", params={"auditor_id": ids["qa1"]}).json()
    assert rows["total"] == 2 and {r["auditor_username"] for r in rows["rows"]} == {"qa1"}

    day = rows["rows"][0]["audit_date"]
    portal = c.get("/api/superadmin/qa/export", params={"start": day, "end": day})
    assert portal.status_code == 200 and portal.headers["x-audit-count"] == "3"
    one = c.get("/api/superadmin/qa/export", params={"start": day, "end": day, "auditor_id": ids["qa2"]})
    assert one.headers["x-audit-count"] == "1" and "qa2" in one.headers["content-disposition"]
    assert c.get("/api/superadmin/qa/export", params={"start": day, "end": day, "auditor_id": 999999}).status_code == 404

    login(c, "head1")  # the QA head's own download of the same period is the same workbook
    head = c.get("/api/admin/export", params={"start": day, "end": day})

    def cells(content: bytes) -> list:
        ws = openpyxl.load_workbook(io.BytesIO(content)).active
        return [[cell.value for cell in row] for row in ws.iter_rows()]
    assert cells(portal.content) == cells(head.content)
    views = [e for e in _log(c, "admin_view") if e.username == "root1"]
    exports = [e for e in _log(c, "admin_export") if e.username == "root1"]
    assert views and all(e.detail.endswith("(Super Admin portal)") for e in views + exports) and len(exports) == 2
