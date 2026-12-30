"""Account management for the Super Admin portal, and who has the QA Admin panel.

Who has the QA Admin panel (role qa_admin) = the employee codes in QA_ADMIN_EMPLOYEE_CODES (server settings)
plus the accounts a Super Admin granted it to in the portal (c360_qa_admin_grants). Both are checked again on
every admin request (app.api.deps.current_qa_admin), so taking either away closes the panel at once.

Accounts:
  * QA auditors sign in with their Customer360 employee code and password (QA360 stores no password for them).
    They get a c360_users row at their first sign-in, or earlier when a Super Admin adds them by employee code
    (looked up read-only in Customer360; only active quality analysts) as QA Auditor or QA Admin. A Super Admin
    can deactivate/reactivate them (a deactivated account can't sign in, even with the right Customer360
    password), unlock them, and give or take away the QA Admin panel. Customer360 accounts themselves are never
    created or changed from QA360 (the business DB is read-only).
  * Super Admin accounts are local (own password, scrypt). A Super Admin can create them, reset their password,
    and deactivate/reactivate them, but never deactivate themselves or the last active Super Admin.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import QA_ADMIN_ROLE, SUPER_ADMIN_ROLE, hash_password, validate_password_strength
from app.db.appdb import AUDIT_ACTIVE, AppDB, QAAdminGrant, QAAudit, SessionRow, User, utcnow
from app.services.customer360_auth import lookup_c360_user

if TYPE_CHECKING:
    from app.services.auth import AuthService

# Stored in c360_users.password_hash for Customer360 (employee-code) accounts; see app.services.auth.
EXTERNAL_PASSWORD_HASH = "external:customer360"
QA_ROLES = ("qa_auditor", QA_ADMIN_ROLE)
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
EMPLOYEE_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CODES_TTL_S = 30  # another process's grant shows here within this long; this process's own changes at once


class QAAdminList:
    """The usernames (lower-case employee codes) that have the QA Admin panel: settings + portal grants."""

    def __init__(self, appdb: AppDB, settings: Settings) -> None:
        self.db = appdb
        self.s = settings
        self._lock = threading.Lock()
        self._cached: tuple[float, frozenset[str]] | None = None

    def granted(self) -> frozenset[str]:
        with self._lock:
            if self._cached and time.monotonic() - self._cached[0] < CODES_TTL_S:
                return self._cached[1]
        with self.db.session() as ses:
            names = frozenset(u.lower() for u in ses.scalars(select(QAAdminGrant.username)))
        with self._lock:
            self._cached = (time.monotonic(), names)
        return names

    def codes(self) -> frozenset[str]:
        return self.s.qa_admin_codes | self.granted()

    def source(self, username: str) -> str | None:
        """'settings' (QA_ADMIN_EMPLOYEE_CODES), 'portal' (granted by a Super Admin) or None."""
        u = username.lower()
        return "settings" if u in self.s.qa_admin_codes else "portal" if u in self.granted() else None

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None


def _iso(v: datetime | None) -> str | None:
    return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


def _aware(v: datetime | None) -> datetime | None:
    return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc))


class AccountsService:
    def __init__(self, appdb: AppDB, settings: Settings, auth: "AuthService") -> None:
        self.db = appdb
        self.s = settings
        self.auth = auth
        self.qa_admins: QAAdminList = auth.qa_admins

    # ------------------------------------------------------------------ list --
    def list(self) -> list[dict[str, Any]]:
        now = utcnow()
        with self.db.session() as ses:
            users = list(ses.scalars(select(User).order_by(User.id)))
            sessions = dict(ses.execute(select(SessionRow.user_id, func.count()).group_by(SessionRow.user_id)).all())
            audits = dict(ses.execute(select(QAAudit.auditor_id, func.count(QAAudit.id))
                                      .where(QAAudit.status == AUDIT_ACTIVE).group_by(QAAudit.auditor_id)).all())
        return [self._row(u, now, int(sessions.get(u.id, 0)), int(audits.get(u.id, 0))) for u in users]

    def _row(self, u: User, now: datetime, sessions: int = 0, audits: int = 0) -> dict[str, Any]:
        locked = _aware(u.locked_until)
        external = u.password_hash == EXTERNAL_PASSWORD_HASH
        return {
            "id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
            "is_active": bool(u.is_active),
            "kind": "customer360" if external else "local",  # how the account signs in
            "locked": bool(locked and locked > now),
            "locked_until": _iso(locked) if locked and locked > now else None,
            "created_at": _iso(u.created_at), "last_login_at": _iso(u.last_login_at),
            "last_logout_at": _iso(u.last_logout_at),
            "open_sessions": sessions, "audits": audits,
            "qa_admin": u.role != SUPER_ADMIN_ROLE and self.qa_admins.source(u.username) is not None,
            "qa_admin_source": None if u.role == SUPER_ADMIN_ROLE else self.qa_admins.source(u.username),
        }

    def _get(self, ses, user_id: int) -> User:  # noqa: ANN001
        user = ses.get(User, user_id)
        if user is None:
            raise ApiError(404, "not_found", "No such account.")
        return user

    def _one(self, user_id: int) -> dict[str, Any]:
        with self.db.session() as ses:
            u = self._get(ses, user_id)
            sessions = ses.scalar(select(func.count()).select_from(SessionRow).where(SessionRow.user_id == u.id)) or 0
            audits = ses.scalar(select(func.count(QAAudit.id)).where(
                QAAudit.auditor_id == u.id, QAAudit.status == AUDIT_ACTIVE)) or 0
            return self._row(u, utcnow(), int(sessions), int(audits))

    # ------------------------------------------------------------- changes --
    def set_active(self, actor: User, user_id: int, active: bool) -> tuple[dict[str, Any], str]:
        with self.db.session() as ses:
            u = self._get(ses, user_id)
            if bool(u.is_active) == active:
                return self._one(user_id), f"{u.username} already {'active' if active else 'deactivated'}"
            if not active:
                if u.id == actor.id:
                    raise ApiError(400, "cannot_deactivate_self", "You can't deactivate your own account.")
                if u.role == SUPER_ADMIN_ROLE:
                    others = ses.scalar(select(func.count(User.id)).where(
                        User.role == SUPER_ADMIN_ROLE, User.is_active.is_(True), User.id != u.id)) or 0
                    if not others:
                        raise ApiError(400, "last_super_admin", "This is the only active Super Admin account.")
            u.is_active = active
            if active:
                u.failed_logins, u.locked_until = 0, None
            ses.commit()
            name = u.username
        if not active:
            self.auth.revoke_all_for_user(user_id)  # signed out everywhere, at once
        else:
            self.auth.forget_user(user_id)
        return self._one(user_id), f"{'reactivated' if active else 'deactivated'} {name}"

    def set_qa_admin(self, actor: User, user_id: int, on: bool) -> tuple[dict[str, Any], str]:
        with self.db.session() as ses:
            u = self._get(ses, user_id)
            if u.role not in QA_ROLES:
                raise ApiError(400, "not_a_qa_account", "Only QA auditor accounts can have the QA Admin panel.")
            src = self.qa_admins.source(u.username)
            if on:
                if src is None:
                    ses.add(QAAdminGrant(username=u.username.lower(), granted_by=actor.username, granted_at=utcnow()))
                u.role = QA_ADMIN_ROLE
            else:
                if src == "settings":
                    raise ApiError(409, "set_in_settings",
                                   "This QA Admin is set in the server settings (QA_ADMIN_EMPLOYEE_CODES). "
                                   "Ask the deployment team to remove the code there.")
                ses.execute(delete(QAAdminGrant).where(QAAdminGrant.username == u.username.lower()))
                u.role = self.s.external_auth_role if u.role == QA_ADMIN_ROLE else u.role
            ses.commit()
            name = u.username
        self.qa_admins.invalidate()
        self.auth.forget_user(user_id)
        return self._one(user_id), f"QA Admin panel {'given to' if on else 'taken from'} {name}"

    def unlock(self, user_id: int) -> tuple[dict[str, Any], str]:
        with self.db.session() as ses:
            u = self._get(ses, user_id)
            u.failed_logins, u.locked_until = 0, None
            ses.commit()
            name = u.username
        return self._one(user_id), f"unlocked {name}"

    # ------------------------------------------------- QA auditors (Customer360) --
    def lookup_auditor(self, employee_code: str) -> dict[str, Any]:
        """Who an employee code is in Customer360 and whether it can be added to QA360. Reads only.

        status: ready (can be added) | registered (already has a QA360 account) | not_found | inactive
        (deactivated or deleted in Customer360) | not_qa (its Customer360 user type can't sign in to QA360)."""
        code = (employee_code or "").strip()
        if not EMPLOYEE_CODE_RE.match(code):
            raise ApiError(400, "invalid_code", "Enter an employee code (letters, digits, '.', '_' or '-').")
        reader = self.auth.c360_reader
        if reader is None or not self.s.external_auth_enabled:
            raise ApiError(400, "customer360_off",
                           "Customer360 sign-in is turned off on this server, so auditors can't be added.")
        row = lookup_c360_user(reader, code)
        if row is None:
            return {"employee_code": code, "status": "not_found", "name": None, "user_type": None, "account": None}
        username = row["employee_code"].strip().lower()
        with self.db.session() as ses:
            existing = ses.scalar(select(User).where(User.username == username))
            account = self._row(existing, utcnow()) if existing is not None else None
        status = ("registered" if account else "inactive" if not row["active"]
                  else "ready" if row["user_type"] in self.s.external_auth_user_types else "not_qa")
        return {"employee_code": row["employee_code"], "status": status, "name": row["name"],
                "user_type": row["user_type"], "account": account,
                "settings_admin": username in self.s.qa_admin_codes}

    def register_auditor(self, actor: User, employee_code: str, role: str) -> tuple[dict[str, Any], str]:
        """Add a Customer360 quality analyst to QA360 before their first sign-in, as QA Auditor or QA Admin.
        They sign in with their own Customer360 password; QA360 stores none."""
        if role not in QA_ROLES:
            raise ApiError(400, "invalid_role", "Choose QA Auditor or QA Admin.")
        info = self.lookup_auditor(employee_code)
        refusals = {
            "not_found": (404, "c360_not_found", "No Customer360 user has this employee code."),
            "inactive": (400, "c360_inactive", "This Customer360 account is deactivated or deleted."),
            "not_qa": (400, "c360_not_qa",
                       "This person isn't a quality analyst in Customer360, so they can't sign in to QA360. "
                       "Ask the Customer360 team to change their user type first."),
            "registered": (409, "already_registered", "This person already has a QA360 account."),
        }
        if info["status"] in refusals:
            raise ApiError(*refusals[info["status"]])
        username = info["employee_code"].strip().lower()
        if username in self.s.qa_admin_codes:
            role = QA_ADMIN_ROLE  # the server settings make them QA Admin at every sign-in anyway
        with self.db.session() as ses:
            u = User(username=username, display_name=str(info["name"])[:128], role=role,
                     password_hash=EXTERNAL_PASSWORD_HASH, is_active=True, created_at=utcnow())
            ses.add(u)
            if role == QA_ADMIN_ROLE and username not in self.s.qa_admin_codes \
                    and ses.get(QAAdminGrant, username) is None:
                ses.add(QAAdminGrant(username=username, granted_by=actor.username, granted_at=utcnow()))
            try:
                ses.commit()
            except IntegrityError:  # added at the same moment by someone else (or their first sign-in)
                ses.rollback()
                raise ApiError(409, "already_registered", "This person already has a QA360 account.") from None
            new_id = u.id
        self.qa_admins.invalidate()
        label = "QA Admin" if role == QA_ADMIN_ROLE else "QA Auditor"
        return self._one(new_id), f"added {username} ({info['name']}) as {label}"

    def create_super_admin(self, actor: User, username: str, display_name: str,
                           password: str) -> tuple[dict[str, Any], str]:
        uname = (username or "").strip().lower()
        name = " ".join((display_name or "").split())[:128]
        if not USERNAME_RE.match(uname):
            raise ApiError(400, "invalid_username",
                           "Username: 3–64 characters, lower-case letters, digits, '.', '_' or '-'.")
        if not name:
            raise ApiError(400, "invalid_name", "Enter the person's name.")
        self._check_password(password)
        with self.db.session() as ses:
            if ses.scalar(select(User.id).where(User.username == uname)) is not None:
                raise ApiError(409, "username_taken", "An account with this username already exists.")
            u = User(username=uname, display_name=name, role=SUPER_ADMIN_ROLE, password_hash=hash_password(password),
                     is_active=True, created_at=utcnow())
            ses.add(u)
            ses.commit()
            new_id = u.id
        return self._one(new_id), f"created Super Admin {uname}"

    def set_password(self, actor: User, user_id: int, password: str) -> tuple[dict[str, Any], str]:
        with self.db.session() as ses:
            u = self._get(ses, user_id)
            if u.password_hash == EXTERNAL_PASSWORD_HASH:
                raise ApiError(400, "customer360_account",
                               "This account signs in with its Customer360 password; change it in Customer360.")
            self._check_password(password)
            u.password_hash = hash_password(password)
            u.failed_logins, u.locked_until = 0, None
            ses.commit()
            name = u.username
        self.auth.revoke_all_for_user(user_id)  # the old password's sessions end
        return self._one(user_id), f"password reset for {name}"

    @staticmethod
    def _check_password(password: str) -> None:
        try:
            validate_password_strength(password or "")
        except ValueError as exc:
            raise ApiError(400, "weak_password", str(exc)) from None
