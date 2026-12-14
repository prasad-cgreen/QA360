import pytest

from app.core.errors import ApiError
from app.core.logging import scrub
from app.core.security import RefSigner, hash_password, verify_password
from app.db.business import assert_read_only_sql, quote_ident
from app.services.masking import mask_address, mask_email, mask_phone, mask_value
from app.services.normalize import classify, normalize_phone

LOAN_RX = r"^[A-Za-z0-9][A-Za-z0-9\-/]{4,39}$"


@pytest.mark.parametrize("raw", ["9876543210", "+91 98765 43210", "919876543210", "09876543210",
                                 "+91-98765-43210", "(+91) 9876543210", "0091 9876543210"])
def test_phone_normalization_variants(raw):
    assert normalize_phone(raw, "91", 10) == "9876543210"


@pytest.mark.parametrize("raw", ["12345", "1234567890", "98765432101234", "98765abc10", "+1 415 555 0101"])
def test_phone_rejects_invalid(raw):
    assert normalize_phone(raw, "91", 10) is None


def test_classify_auto_phone_and_loan():
    nq = classify("+91 98765 43210", "auto", cc="91", length=10, loan_pattern=LOAN_RX)
    assert nq.type == "phone" and "919876543210" in nq.variants and "+919876543210" in nq.variants
    nq = classify("ln-000123", "auto", cc="91", length=10, loan_pattern=LOAN_RX)
    assert nq.type == "loan" and nq.canonical == "LN-000123" and "ln-000123" in nq.variants


def test_classify_rejects_wildcards_and_garbage():
    for bad in ["%", "98765%", "' OR 1=1 --", "", "a" * 41, "ab"]:
        with pytest.raises(ApiError):
            classify(bad, "auto", cc="91", length=10, loan_pattern=LOAN_RX)
    with pytest.raises(ApiError):
        classify("LN-0001", "phone", cc="91", length=10, loan_pattern=LOAN_RX)


def test_masking():
    assert mask_phone("9876543210") == "98XXXXX210"
    assert mask_phone("+91 98765 43210") == "98XXXXX210"
    assert mask_email("rahul.s@example.com") == "r***@example.com"
    assert "Flat" not in mask_address("Flat 4, MG Road, Pune 411001")
    assert mask_value("9876543210", "phone", can_view_pii=True) == "9876543210"
    assert mask_value("Some Name", "name", can_view_pii=False) == "Some Name"  # names visible to agents


def test_read_only_guard():
    assert_read_only_sql("SELECT `id` FROM `dossier` WHERE `id` IN (:p0)")
    assert_read_only_sql("SELECT `call`, `set`, `updated_at` FROM `t`")  # identifiers are fine
    for bad in ["DELETE FROM dossier", "SELECT 1; DROP TABLE x", "UPDATE t SET a=1",
                "SELECT * FROM t FOR UPDATE", "SELECT 1 INTO OUTFILE '/tmp/x'", "SELECT 1 -- x",
                "SELECT 1 /* x */", "CALL proc()", "SET GLOBAL read_only=0"]:
        with pytest.raises(RuntimeError):
            assert_read_only_sql(bad)


def test_quote_ident_rejects_injection():
    assert quote_ident("customer_contacts") == "`customer_contacts`"
    for bad in ["a`b", "a b", "x;drop", ""]:
        with pytest.raises(ValueError):
            quote_ident(bad)


def test_ref_signer_binding_and_tamper():
    s = RefSigner(b"k" * 32, 60)
    tok = s.sign({"l": [[1, 2]]}, user_id=7, purpose="customer")
    assert s.verify(tok, 7, "customer") == {"l": [[1, 2]]}
    for uid, purpose in [(8, "customer"), (7, "loan")]:
        with pytest.raises(ApiError):
            s.verify(tok, uid, purpose)
    import base64
    assert b"customer" not in base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))  # encrypted, not just signed
    tampered = tok[:20] + ("A" if tok[20] != "A" else "B") + tok[21:]
    with pytest.raises(ApiError):
        s.verify(tampered, 7, "customer")
    expired = RefSigner(b"k" * 32, -1).sign({"l": []}, 7, "customer")
    with pytest.raises(ApiError):
        s.verify(expired, 7, "customer")


def test_password_hashing():
    h = hash_password("Correct-Horse-9")
    assert verify_password("Correct-Horse-9", h) and not verify_password("wrong", h)


def test_log_scrubbing():
    out = scrub("user searched 9876543210 email a.b@x.com password=hunter2")
    assert "9876543210" not in out and "a.b@x.com" not in out and "hunter2" not in out


# ------------------------------------------------------------ rate limiter / client IP --
def test_limiter_counts_failures_only():
    from app.core.ratelimit import SlidingWindowLimiter

    lim = SlidingWindowLimiter()
    assert lim.blocked("k", 2, 60) is None  # checking records nothing
    assert lim.blocked("k", 2, 60) is None
    lim.record("k", 60)
    lim.record("k", 60)
    assert 1 <= lim.blocked("k", 2, 60) <= 61
    lim.clear("k")
    assert lim.blocked("k", 2, 60) is None


def test_limiter_drops_stale_keys_when_full(monkeypatch):
    from app.core import ratelimit

    monkeypatch.setattr(ratelimit, "MAX_KEYS", 3)
    clock = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock[0])
    lim = ratelimit.SlidingWindowLimiter()
    for k in ("a", "b", "c"):
        lim.record(k, 60)
    clock[0] += 61  # a, b, c are now outside every window
    lim.record("d", 60)  # 4 keys > MAX_KEYS: the stale ones go
    assert set(lim._hits) == {"d"}


def _req(xff: str | None, peer: str = "10.0.0.5"):
    from starlette.requests import Request

    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


@pytest.mark.parametrize(("count", "xff", "expected"), [
    (0, "203.0.113.7", "10.0.0.5"),                    # proxy headers not trusted: the TCP peer
    (1, "203.0.113.7", "203.0.113.7"),                 # bundled nginx overwrites the header
    (1, "6.6.6.6, 203.0.113.7", "203.0.113.7"),        # client-supplied entries on the left are ignored
    (1, "203.0.113.7:51234", "203.0.113.7"),           # IIS ARR style ip:port
    (1, "[2001:db8::1]:443", "2001:db8::1"),
    (1, "2001:db8::1", "2001:db8::1"),
    (1, "not-an-ip", "10.0.0.5"),                      # garbage never becomes a rate-limit key
    (1, None, "10.0.0.5"),                             # no proxy in front (e.g. local dev): the TCP peer
    (2, "203.0.113.7", "10.0.0.5"),                    # fewer entries than proxies: don't guess
])
def test_client_ip(count, xff, expected):
    from types import SimpleNamespace

    from app.api.deps import client_ip

    assert client_ip(_req(xff), SimpleNamespace(trusted_proxy_count=count)) == expected
