"""Password hashing, signed opaque references, keyed hashing for audit, RBAC."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.errors import ApiError

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---------------------------------------------------------------- RBAC -------
# `qa_auditor` performs call-QUALITY audits (qa_audit), and only ever sees their own audits.
# The ACCESS audit log, every user's login/logout history and system status (view_audit) belong to the separate
# Super Admin portal (/superadmin, /api/superadmin/*) and the `super_admin` role only. A super_admin account
# signs in ONLY there (never to the regular app), and regular accounts can never sign in there.
# `qa_admin` is the head of the QA team: a QA auditor who also has the QA Admin panel (qa_admin: every auditor's
# audits, performance and exports). Only employee codes listed in QA_ADMIN_EMPLOYEE_CODES get this role, and the
# list is checked again on every admin request (app.api.deps.current_qa_admin).
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "agent": frozenset({"search", "view_customer"}),
    "supervisor": frozenset({"search", "view_customer", "view_pii"}),
    "auditor": frozenset(),
    "qa_auditor": frozenset({"search", "view_customer", "qa_audit"}),
    "qa_admin": frozenset({"search", "view_customer", "qa_audit", "qa_admin"}),
    "admin": frozenset({"search", "view_customer", "view_pii", "manage_users", "qa_audit"}),
    "super_admin": frozenset({"view_audit"}),
}
SUPER_ADMIN_ROLE = "super_admin"
QA_ADMIN_ROLE = "qa_admin"
ROLES = tuple(ROLE_PERMISSIONS)


def permissions_for(role: str) -> frozenset[str]:
    return ROLE_PERMISSIONS.get(role, frozenset())


# ------------------------------------------------------- password hashing ----
# scrypt (stdlib) — memory-hard, no native dependency needed.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _DKLEN = 2**15, 8, 1, 64


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_DKLEN, maxmem=2**26)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, n, r, p, salt, dk = encoded.split("$")
        if algo != "scrypt":
            return False
        expected = _unb64(dk)
        got = hashlib.scrypt(
            password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected), maxmem=2**26
        )
        return hmac.compare_digest(got, expected)
    except Exception:
        return False


# Used to equalize timing when the username does not exist.
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def validate_password_strength(password: str) -> None:
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters")
    classes = sum(
        [any(c.islower() for c in password), any(c.isupper() for c in password),
         any(c.isdigit() for c in password), any(not c.isalnum() for c in password)]
    )
    if classes < 3:
        raise ValueError("Password must mix at least 3 of: lowercase, uppercase, digits, symbols")


# ---------------------------------------------------------- signing ----------
class RefSigner:
    """Opaque, user-bound, expiring references to records found by a search.

    Clients can only open records they legitimately found, so there is no ID enumeration
    and bulk extraction is limited.
    """

    def __init__(self, secret: bytes, ttl_seconds: int) -> None:
        self._key = hashlib.sha256(b"c360-ref|" + secret).digest()
        self._ttl = ttl_seconds

    # AES-256-GCM: authenticated (tamper-proof) AND encrypted, so internal row ids aren't visible to clients.
    def sign(self, payload: dict[str, Any], user_id: int, purpose: str) -> str:
        body = {"p": purpose, "u": user_id, "e": int(time.time()) + self._ttl, "d": payload}
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True, default=str).encode()
        nonce = secrets.token_bytes(12)
        return _b64(nonce + AESGCM(self._key).encrypt(nonce, raw, b"c360-ref-v1"))

    def verify(self, token: str, user_id: int, purpose: str) -> dict[str, Any]:
        try:
            if len(token) > 8192:
                raise ValueError("too long")
            blob = _unb64(token)
            body = json.loads(AESGCM(self._key).decrypt(blob[:12], blob[12:], b"c360-ref-v1"))
        except Exception:
            raise ApiError(404, "not_found", "This record link is invalid. Please search again.") from None
        if body.get("p") != purpose or body.get("u") != user_id:
            raise ApiError(404, "not_found", "This record link is invalid. Please search again.")
        if body.get("e", 0) < time.time():
            raise ApiError(404, "not_found", "This record link has expired. Please search again.")
        return body["d"]


def keyed_hash(secret: bytes, value: str) -> str:
    """Deterministic keyed hash, e.g. so auditors can check whether a given number was searched."""
    return hmac.new(hashlib.sha256(b"c360-audit|" + secret).digest(), value.encode(), hashlib.sha256).hexdigest()


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    """Sessions are stored by digest, so a leaked app DB doesn't leak live session tokens."""
    return hashlib.sha256(token.encode()).hexdigest()
