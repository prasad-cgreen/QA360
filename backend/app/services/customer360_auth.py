"""Authenticate QA auditors against the Customer360 users table (the read-only business DB,
e.g. appcgreennewdb.users).

The main app login verifies an auditor's employee code + password against this production table using
bcrypt (Laravel `$2y$` hashes), WITHOUT decrypting anything: the entered password is hashed and compared,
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

from app.core.errors import DataSourceUnavailable

log = logging.getLogger(__name__)

# A read-only SELECT against the business DB: (sql, params) -> rows. Satisfied by ReadOnlyDB.select.
Reader = Callable[[str, Mapping[str, Any] | None], list[dict[str, Any]]]

# A valid bcrypt hash of a random string. Compared against when the employee code is unknown or has no
# password, so the response time does not reveal whether a code exists (defends against user enumeration).
_DUMMY_HASH = bcrypt.hashpw(secrets.token_urlsafe(24).encode(), bcrypt.gensalt(rounds=12))

# Only these columns are read. Deliberately excludes the encrypted PII columns (email, mobile_no, etc.).
_LOOKUP_SQL = (
    "SELECT id, name, employee_code, alias, ozonetel_agent_id, password, user_type, "
    "is_active, is_deleted FROM users WHERE employee_code = :employee_code LIMIT 1"
)

# bcrypt (like PHP password_hash / Laravel) only uses the first 72 bytes of the password.
_BCRYPT_MAX_BYTES = 72


@dataclass(frozen=True)
class C360Identity:
    """A verified Customer360 user who is allowed to sign in to QA360. No secrets.

    `employee_code` is the login identifier (what the auditor types); `alias` is kept for reference/display
    only and may be absent."""
    external_id: int
    employee_code: str
    name: str
    user_type: str
    alias: str | None = None
    ozonetel_agent_id: str | None = None


def _bcrypt_matches(password: str, stored_hash: bytes) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:_BCRYPT_MAX_BYTES], stored_hash)
    except (ValueError, TypeError):
        return False


# For the Super Admin's "add QA auditor": who an employee code is, without the password column.
_INFO_SQL = (
    "SELECT id, name, employee_code, user_type, is_active, is_deleted "
    "FROM users WHERE employee_code = :employee_code LIMIT 1"
)


def lookup_c360_user(reader: Reader, employee_code: str) -> dict[str, Any] | None:
    """The Customer360 users row for an employee code (no password, no PII columns), or None. Read-only.
    A business-DB outage raises DataSourceUnavailable (shown as 503)."""
    code = (employee_code or "").strip()
    if not code:
        return None
    rows = reader(_INFO_SQL, {"employee_code": code})
    if not rows:
        return None
    r = rows[0]
    return {"external_id": int(r["id"]), "employee_code": r["employee_code"],
            "name": (r.get("name") or r["employee_code"]), "user_type": r.get("user_type") or "",
            "active": int(r.get("is_active") or 0) == 1 and int(r.get("is_deleted") or 0) != 1}


def verify_c360_login(
    reader: Reader, employee_code: str, password: str, allowed_types: frozenset[str]
) -> C360Identity | None:
    """Return the identity when employee code + password is valid AND the user may sign in; otherwise None.

    Always performs exactly one bcrypt comparison (the real stored hash, or a dummy), so a failed login
    takes the same time whether or not the employee code exists. Never raises for a bad login; a lookup
    error is logged and treated as "no such user".
    """
    employee_code = (employee_code or "").strip()
    row: dict[str, Any] | None = None
    if employee_code:
        try:
            rows = reader(_LOOKUP_SQL, {"employee_code": employee_code})
            row = rows[0] if rows else None
        except DataSourceUnavailable:
            # The business DB / SSH tunnel is down. Surface a truthful 503 instead of silently
            # becoming "no such user" (which would wrongly show as 401 wrong-password).
            raise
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
        alias=row.get("alias"),
        name=(row.get("name") or row["employee_code"]),
        employee_code=row["employee_code"],
        user_type=row["user_type"],
        ozonetel_agent_id=row.get("ozonetel_agent_id"),
    )
