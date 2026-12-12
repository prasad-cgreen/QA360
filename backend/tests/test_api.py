from sqlalchemy import select

from app.db.appdb import AuditLog, User
from tests.conftest import PASSWORD, login, superadmin_login


def search(client, q, t="auto"):
    return client.post("/api/search", json={"query": q, "type": t})


def test_health_public_status_private(client):
    assert client.get("/api/health/live").json() == {"status": "ok"}
    assert client.get("/api/system/status").status_code == 401
    login(client, "agent1")
    st = client.get("/api/system/status").json()
    assert st["data_source"] == "mock" and st["mapping_status"] == "mock" and st["status"] == "ok"


def test_csrf_header_required(client):
    r = client.post("/api/auth/login", json={"username": "agent1", "password": PASSWORD},
                    headers={"X-Requested-With": ""})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"


def test_login_failure_and_lockout(client):
    for _ in range(5):
        r = client.post("/api/auth/login", json={"username": "agent1", "password": "nope"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"username": "agent1", "password": PASSWORD})
    assert r.status_code == 429 and r.json()["error"]["code"] == "account_locked"


def test_unknown_user_same_error(client):
    r = client.post("/api/auth/login", json={"username": "ghost", "password": "x"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"


def test_session_cookie_flags(client):
    r = client.post("/api/auth/login", json={"username": "agent1", "password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie


def test_search_phone_masked_for_agent(client):
    login(client, "agent1")
    r = search(client, "+91 90000 00001")
    assert r.status_code == 200
    body = r.json()
    assert body["data_source"] == "mock" and body["query_type"] == "phone"
    assert body["normalized"] == "90XXXXX001"
    assert len(body["results"]) == 1
    assert body["results"][0]["customer"]["mobile"] == "90XXXXX001"
    assert "9000000001" not in r.text  # raw number never in the response


def test_search_phone_unmasked_for_supervisor(client):
    login(client, "sup1")
    body = search(client, "9000000001").json()
    assert body["results"][0]["customer"]["mobile"] == "9000000001"


def test_shared_phone_returns_multiple_customers(client):
    login(client, "agent1")
    body = search(client, "9000000003").json()
    assert len(body["results"]) == 2


def test_search_loan_and_dedupe(client):
    login(client, "agent1")
    body = search(client, "mock-ln-0002", "loan").json()
    assert body["query_type"] == "loan"
    loans = [l["loan_account_number"] for r in body["results"] for l in r["loans"]]
    assert len(loans) == len(set(loans))  # duplicate allocation rows collapsed into one loan
    assert "MOCK-LN-0002" in loans


def test_no_results_and_invalid(client):
    login(client, "agent1")
    assert search(client, "9999999999").json()["results"] == []
    r = search(client, "%%%")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_query"


def test_overview_and_sections(client):
    login(client, "agent1")
    res = search(client, "9000000003").json()["results"]
    ref = next(r["ref"] for r in res if len(r["loans"]) == 3)
    ov = client.get(f"/api/customers/{ref}/overview").json()
    assert ov["kpis"]["total_loans"] == 3
    assert ov["customer"]["fields"]["email"].startswith("c***@")
    keys = {s["key"]: s for s in ov["sections"]}
    assert keys["addresses"]["available"] is False

    p1 = client.get(f"/api/customers/{ref}/sections/communications", params={"page_size": 5}).json()
    assert p1["available"] and len(p1["rows"]) == 5 and p1["has_more"] is True
    assert all("loan_account_number" in r for r in p1["rows"])
    p2 = client.get(f"/api/customers/{ref}/sections/communications", params={"page_size": 5, "page": 2}).json()
    assert p1["rows"] != p2["rows"]

    loan_ref = ov["loans"][0]["loan_ref"]
    lan = ov["loans"][0]["fields"]["loan_account_number"]
    one = client.get(f"/api/customers/{ref}/sections/payments", params={"loan_ref": loan_ref, "page_size": 50}).json()
    assert {r["loan_account_number"] for r in one["rows"]} == {lan}

    srt = client.get(f"/api/customers/{ref}/sections/payments",
                     params={"sort": "amount", "dir": "asc", "page_size": 50}).json()
    amounts = [float(r["amount"]) for r in srt["rows"]]
    assert amounts == sorted(amounts)

    flt = client.get(f"/api/customers/{ref}/sections/payments",
                     params={"filter_field": "status", "filter_value": "Success", "page_size": 50}).json()
    assert all(r["status"] == "Success" for r in flt["rows"])

    bad = client.get(f"/api/customers/{ref}/sections/payments", params={"sort": "remarks"})
    assert bad.status_code == 400
    na = client.get(f"/api/customers/{ref}/sections/addresses").json()
    assert na["available"] is False and na["rows"] == []
    assert client.get(f"/api/customers/{ref}/sections/payments", params={"page_size": 500}).status_code == 400


def test_refs_bound_to_user_and_customer(client):
    login(client, "agent1")
    res = search(client, "9000000003").json()["results"]
    ref_a, ref_b = res[0]["ref"], res[1]["ref"]
    loan_of_b = res[1]["loans"][0]["loan_ref"]
    r = client.get(f"/api/customers/{ref_a}/sections/payments", params={"loan_ref": loan_of_b})
    assert r.status_code == 404  # loan from another customer
    client.post("/api/auth/logout")
    login(client, "agent2")
    assert client.get(f"/api/customers/{ref_a}/overview").status_code == 404  # another user's ref
    assert client.get("/api/customers/forged.token/overview").status_code == 404


SUPERADMIN_APIS = ("/api/superadmin/audit", "/api/superadmin/login-history", "/api/superadmin/status",
                   "/api/superadmin/auth/me", "/api/superadmin/users")


def test_rbac(client):
    login(client, "aud1")
    assert search(client, "9000000001").status_code == 403
    for name in ("agent1", "admin1", "aud1"):  # no regular session reaches the Super Admin APIs
        client.post("/api/auth/logout")
        login(client, name)
        for path in SUPERADMIN_APIS:
            assert client.get(path).status_code == 401, path
    assert client.get("/api/audit").status_code == 404  # the old addresses are gone
    assert client.get("/api/login-history").status_code == 404
    superadmin_login(client)
    for path in SUPERADMIN_APIS:
        assert client.get(path).status_code == 200, path


def test_superadmin_accounts_and_regular_accounts_use_separate_doors(client):
    # a super admin cannot sign in to the regular app
    r = client.post("/api/auth/login", json={"username": "root1", "password": PASSWORD})
    assert r.status_code == 403 and r.json()["error"]["code"] == "use_superadmin_portal"
    # a regular account (even admin) cannot sign in to the portal; same answer as a wrong password
    for name in ("admin1", "agent1"):
        r = client.post("/api/superadmin/auth/login", json={"username": name, "password": PASSWORD})
        assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"
    with client.app_state.container.appdb.session() as s:  # a correct password at the wrong door is no lockout
        assert s.scalar(select(User.failed_logins).where(User.username == "admin1")) == 0
    superadmin_login(client)
    cookie = next(c for c in client.cookies.jar if c.name == "c360_admin_session")
    assert cookie.path == "/api/superadmin" and cookie.has_nonstandard_attr("HttpOnly")
    # the portal session is not a regular session
    assert client.get("/api/auth/me").status_code == 401
    assert search(client, "9000000001").status_code == 401
    assert client.post("/api/superadmin/auth/logout").status_code == 204
    assert client.get("/api/superadmin/login-history").status_code == 401


def test_superadmin_portal_login_and_logout_are_recorded(client):
    client.post("/api/superadmin/auth/login", json={"username": "root1", "password": "wrong-password-1"})
    superadmin_login(client)
    client.post("/api/superadmin/auth/logout")
    with client.app_state.container.appdb.session() as s:
        acts = [(a.action, a.status, a.detail) for a in s.scalars(select(AuditLog).where(AuditLog.username == "root1")
                                                                 .order_by(AuditLog.id))]
    assert acts == [("login_failed", "invalid_credentials", "Super Admin portal"), ("login", "ok", "Super Admin portal"),
                    ("logout", "ok", "Super Admin portal")]


def test_audit_trail_records_searches_without_raw_values(client):
    login(client, "agent1")
    search(client, "9000000001")
    client.post("/api/auth/logout")
    superadmin_login(client)
    rows = client.get("/api/superadmin/audit", params={"username": "agent1"}).json()["rows"]
    actions = [r["action"] for r in rows]
    assert "search" in actions and "login" in actions and "access_denied" not in actions
    s = next(r for r in rows if r["action"] == "search")
    assert "9000000001" not in s["detail"] and "90XXXXX001" in s["detail"]
    denied = client.get("/api/superadmin/audit", params={"action": "access_denied"}).json()["rows"]
    assert denied == []


def test_rate_limit_and_quota(client, settings):
    st = client.app_state.container.settings  # type: ignore[attr-defined]
    st.rate_search_per_minute = 2
    login(client, "agent1")
    assert search(client, "9000000001").status_code == 200
    assert search(client, "9000000002").status_code == 200
    r = search(client, "9000000004")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited" and r.headers["retry-after"]
    st.rate_search_per_minute = 1000
    st.quota_search_per_day = 2
    r = search(client, "9000000004")
    assert r.status_code == 429 and r.json()["error"]["code"] == "quota_exceeded"


def test_logout_invalidates_session(client):
    login(client, "agent1")
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_error_shape_never_leaks(client):
    r = client.get("/api/customers/x/overview")
    assert r.status_code == 401
    err = r.json()["error"]
    assert set(err) >= {"code", "message", "request_id"}


def test_overview_and_sections_include_sources(client):
    login(client, "agent1")
    ref = search(client, "9000000001").json()["results"][0]["ref"]
    ov = client.get(f"/api/customers/{ref}/overview").json()
    assert ov["customer"]["sources"]["name"] == "mock.name"
    assert ov["loans"][0]["sources"]["outstanding_balance"] == "mock.outstanding_balance"
    assert ov["kpi_sources"]["total_outstanding"] == "SUM(mock.outstanding_balance)"
    sec = client.get(f"/api/customers/{ref}/sections/payments").json()
    assert all(c["source"] for c in sec["columns"])


def test_superadmin_user_list_has_no_secrets(client):
    superadmin_login(client)
    users = client.get("/api/superadmin/users").json()["users"]
    assert {x["username"] for x in users} >= {"agent1", "admin1", "root1"}
    assert all("password_hash" not in x and "failed_logins" not in x for x in users)
