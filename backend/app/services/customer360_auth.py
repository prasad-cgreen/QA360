"""Authenticate QA auditors against the Customer360 users table (the read-only business DB,
e.g. appcgreennewdb.users).

The main app login verifies an auditor's alias + password against this production table using bcrypt
(Laravel `$2y$` hashes), WITHOUT decrypting anything: the entered password is hashed and compared,
exactly like Laravel's `Hash::check()`. Only non-PII columns are read; the encrypted PII columns
(email/mobile — Laravel AES-256-CBC ciphertext) are never touched. The read-only connection is used, so
this never writes to the client database.

Downstream, AuthService creates a local `c360_users` mirror row for a valid auditor, so sessions,
audits and login history continue to key off a local User exactly as before.
"""
from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import bcrypt

log = logging.getLogger(__name__)

# A read-only SELECT against the business DB: (sql, params) -> rows. Satisfied by ReadOnlyDB.select.
Reader = Callable[[str, Mapping[str, Any] | None], list[dict[str, Any]]]

# A valid bcrypt hash of a random string. Compared against when the alias is unknown or has no password,
# so the response time does not reveal whether an alias exists (defends against user enumeration).
_DUMMY_HASH = bcrypt.hashpw(secrets.token_urlsafe(24).encode(), bcrypt.gensalt(rounds=12))

# Only these columns are read. Deliberately excludes the encrypted PII columns (email, mobile_no, etc.).
_LOOKUP_SQL = (
    "SELECT id, name, employee_code, alias, ozonetel_agent_id, password, user_type, "
    "is_active, is_deleted FROM users WHERE alias = :alias LIMIT 1"
)

# bcrypt (like PHP password_hash / Laravel) only uses the first 72 bytes of the password.
_BCRYPT_MAX_BYTES = 72


@dataclass(frozen=True)
class C360Identity:
    """A verified Customer360 user who is allowed to sign in to QA360. No secrets."""
    external_id: int
    alias: str
    name: str
    employee_code: str | None
    user_type: str
    ozonetel_agent_id: str | None


def _bcrypt_matches(password: str, stored_hash: bytes) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:_BCRYPT_MAX_BYTES], stored_hash)
    except (ValueError, TypeError):
        return False


def verify_c360_login(
    reader: Reader, alias: str, password: str, allowed_types: frozenset[str]
) -> C360Identity | None:
    """Return the identity when alias + password is valid AND the user may sign in; otherwise None.

    Always performs exactly one bcrypt comparison (the real stored hash, or a dummy), so a failed login
    takes the same time whether or not the alias exists. Never raises for a bad login; a lookup error is
    logged and treated as "no such user".
    """
    alias = (alias or "").strip()
    row: dict[str, Any] | None = None
    if alias:
        try:
            rows = reader(_LOOKUP_SQL, {"alias": alias})
            row = rows[0] if rows else None
        except Exception:
            log.exception("Customer360 auth: users lookup failed")
            row = None

    stored = row.get("password") if row else None
    stored_bytes = stored.encode("utf-8") if isinstance(stored, str) and stored else None
    # Run bcrypt in every case to equalize timing. The password/hash are never logged.
    matched = _bcrypt_matches(password, stored_bytes or _DUMMY_HASH)

    if row is None or stored_bytes is None or not matched:
        return None
    # Correct password, but the account must also be allowed through this door.
    if int(row.get("is_active") or 0) != 1 or int(row.get("is_deleted") or 0) == 1:
        return None
    if (row.get("user_type") or "") not in allowed_types:
        return None

    return C360Identity(
        external_id=int(row["id"]),
        alias=row["alias"],
        name=(row.get("name") or row["alias"]),
        employee_code=row.get("employee_code"),
        user_type=row["user_type"],
        ozonetel_agent_id=row.get("ozonetel_agent_id"),
    )
