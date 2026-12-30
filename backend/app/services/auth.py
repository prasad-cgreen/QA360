"""Local username/password authentication with server-side sessions.

Designed so an SSO/OIDC provider can replace `authenticate()` later: everything downstream only
needs a User row with a role.

Every sign-in attempt is also written to c360_login_history; a successful one is closed (logout_at,
logout_reason, duration) when its session ends: Sign out, absolute expiry (SESSION_ABSOLUTE_HOURS after
sign-in), revocation, or, only when SESSION_IDLE_MINUTES > 0, an idle timeout.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import QA_ADMIN_ROLE, SUPER_ADMIN_ROLE, DUMMY_HASH, new_session_token, token_digest, verify_password
from app.db.appdb import (
    LOGOUT_EXPIRED, LOGOUT_IDLE, LOGOUT_REVOKED, LOGOUT_SIGNED_OUT, AppDB, LoginHistory, SessionRow, User, to_ist,
    utcnow,
)
from app.services.accounts import EXTERNAL_PASSWORD_HASH, QAAdminList
from app.services.customer360_auth import C360Identity, Reader, verify_c360_login


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # SQLite drops tzinfo


log = logging.getLogger(__name__)

SESSION_CACHE_TTL_S = 30  # remote app DB only: re-check a session against the DB at most this often
PURGE_MIN_INTERVAL_S = 30  # remote app DB only: a read of the login history re-sweeps at most this often

# Runs the Customer360 password check alongside the app-DB lockout lookup (independent round trips).
_auth_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="c360-auth")

# EXTERNAL_PASSWORD_HASH (app.services.accounts) is stored in c360_users.password_hash for externally-authenticated
# (Customer360) users. It can never match verify_password() (not a valid scrypt string), so such an account can
# never be signed in via local password, only via the Customer360 door.


class AuthService:
    def __init__(self, appdb: AppDB, settings: Settings, c360_reader: Reader | None = None) -> None:
        self.db = appdb
        self.s = settings
        # Read-only SELECT against the business DB (Customer360 users table). When present and enabled, the
        # main app login authenticates against it instead of local passwords. None in mock/offline mode.
        self.c360_reader = c360_reader
        # token digest -> (monotonic time of last DB check, user). Only used when the app DB is remote
        # (each round trip crosses the SSH bastion); bounded staleness of SESSION_CACHE_TTL_S.
        self._cache: dict[str, tuple[float, User]] = {}
        # Called with the c360_login_history rows of sessions that ended by timeout or revocation (set by
        # main.py to write a session_timeout / session_revoked entry into the audit log).
        self.on_session_end: Callable[[list[LoginHistory]], None] | None = None
        self._last_purge = float("-inf")
        # Who has the QA Admin panel: QA_ADMIN_EMPLOYEE_CODES plus the Super Admin portal's grants.
        self.qa_admins = QAAdminList(appdb, settings)

    def _external_enabled(self) -> bool:
        """The main app login authenticates against the Customer360 users table."""
        return self.c360_reader is not None and self.s.external_auth_enabled

    def authenticate(self, username: str, password: str, portal: str = "app") -> User:
        """Check the credentials, then that the account may use this sign-in door.

        portal="app": the regular app. When external auth is enabled, the employee code + password are
        verified against the Customer360 users table and a local mirror account is provisioned; otherwise a
        local Super Admin account is refused (it uses /superadmin/login).
        portal="superadmin": the Super Admin portal, always local accounts; every non-super-admin account is
        refused with the same message as a wrong password, so the portal reveals nothing about regular
        accounts. A correct password with the wrong door does not count towards the lockout.
        """
        if portal != "superadmin" and self._external_enabled():
            return self._authenticate_external(username, password)
        return self._authenticate_local(username, password, portal)

    def _authenticate_local(self, username: str, password: str, portal: str = "app") -> User:
        with self.db.session() as ses:
            user = ses.scalar(select(User).where(User.username == username.strip().lower()))
            if user is None or not user.is_active:
                verify_password(password, DUMMY_HASH)  # equalize timing
                raise ApiError(401, "invalid_credentials", "Incorrect username or password.")
            now = utcnow()
            locked = _aware(user.locked_until)
            if locked and locked > now:
                mins = max(1, int((locked - now).total_seconds() // 60) + 1)
                raise ApiError(429, "account_locked",
                               f"Too many failed attempts. Try again in about {mins} minute(s).",
                               retry_after=mins * 60)
            if not verify_password(password, user.password_hash):
                user.failed_logins += 1
                if user.failed_logins >= self.s.login_max_failures:
                    user.locked_until = now + timedelta(minutes=self.s.login_lockout_minutes)
                    user.failed_logins = 0
                ses.commit()
                raise ApiError(401, "invalid_credentials", "Incorrect username or password.")
            is_super = user.role == SUPER_ADMIN_ROLE
            if portal == "superadmin" and not is_super:
                raise ApiError(401, "invalid_credentials", "Incorrect username or password.")
            if portal != "superadmin" and is_super:
                raise ApiError(403, "use_superadmin_portal",
                               "This is a Super Admin account. Sign in at the Super Admin portal instead.")
            user.failed_logins = 0
            user.locked_until = None
            user.last_login_at = now
            ses.commit()
            return user

    def _authenticate_external(self, username: str, password: str) -> User:
        """Verify employee code + password against the Customer360 users table, then provision/refresh the
        local mirror account. Lockout is tracked on the mirror row (created on first successful sign-in);
        brute force is also limited by IP at the route. The password is never logged or stored."""
        code_input = (username or "").strip()
        now = utcnow()
        allowed = frozenset(self.s.external_auth_user_types)
        # The business-DB password check and the app-DB lockout lookup are independent: run them at the same
        # time (each costs a bastion round trip). A locked account still gets 429 and its result is discarded.
        pending = _auth_pool.submit(verify_c360_login, self.c360_reader, code_input, password, allowed)  # type: ignore[arg-type]
        # One app-DB session for the lockout check, the failure count and the mirror update, so the mirror row
        # is read once per sign-in.
        with self.db.session() as ses:
            existing = ses.scalar(select(User).where(User.username == code_input.lower()))
            if existing is not None:
                locked = _aware(existing.locked_until)
                if locked and locked > now:
                    mins = max(1, int((locked - now).total_seconds() // 60) + 1)
                    raise ApiError(429, "account_locked",
                                   f"Too many failed attempts. Try again in about {mins} minute(s).",
                                   retry_after=mins * 60)

            identity = pending.result()
            if identity is None:
                if existing is not None:  # count the failure against the known mirror account
                    existing.failed_logins += 1
                    if existing.failed_logins >= self.s.login_max_failures:
                        existing.locked_until = now + timedelta(minutes=self.s.login_lockout_minutes)
                        existing.failed_logins = 0
                    ses.commit()
                raise ApiError(401, "invalid_credentials", "Incorrect username or password.")
            # Deactivated in the Super Admin portal: the right Customer360 password doesn't reopen it. Said only
            # after the password was verified, so it reveals nothing to someone guessing.
            if existing is not None and existing.username == identity.employee_code.strip().lower() \
                    and not existing.is_active:
                raise ApiError(403, "account_disabled",
                               "This account has been deactivated in QA360. Please contact your administrator.")
            return self._provision_external(identity, now, ses, existing)

    def _provision_external(self, identity: C360Identity, now: datetime, ses: Session,
                            known: User | None = None) -> User:
        """Find-or-create the local c360_users mirror for a verified Customer360 auditor and mark it signed
        in. The mirror username is the employee code (what the auditor signs in with). The mirror owns
        sessions/audits; its password_hash is a sentinel that never verifies locally.
        `known`: the mirror row already loaded in `ses` for the typed employee code, if any."""
        username = identity.employee_code.strip().lower()
        # The QA head(s) listed in QA_ADMIN_EMPLOYEE_CODES get the QA Admin panel too; everyone else is an auditor.
        role = QA_ADMIN_ROLE if username in self.qa_admins.codes() else self.s.external_auth_role
        user = known if known is not None and known.username == username else ses.scalar(
            select(User).where(User.username == username))
        if user is None:
            user = User(username=username, display_name=identity.name[:128], role=role,
                        password_hash=EXTERNAL_PASSWORD_HASH, is_active=True, created_at=now)
            ses.add(user)
        else:
            user.display_name = identity.name[:128]  # keep in step with Customer360
            if user.role != SUPER_ADMIN_ROLE:  # never silently downgrade/upgrade a super admin
                user.role = role
        user.failed_logins = 0
        user.locked_until = None
        user.last_login_at = now
        ses.commit()
        return user

    def create_session(self, user: User, ip: str | None, ua: str | None) -> str:
        token = new_session_token()
        digest = token_digest(token)
        ua = (ua or "")[:256]
        with self.db.session() as ses:
            row = SessionRow(token_digest=digest, user_id=user.id, ip=ip, user_agent=ua)
            ses.add(row)
            now = utcnow()
            row.created_at = row.last_seen_at = now
            # Same transaction: a session never exists without its history row.
            ses.add(LoginHistory(
                user_id=user.id, username=user.username, role=user.role, result="ok", session_digest=digest,
                login_at=now, login_at_ist=to_ist(now), ip=ip, user_agent=ua or None,
            ))
            ses.commit()
        if self.db.remote:  # the page's first /auth/me right after sign-in needs no round trip
            self._cache[digest] = (time.monotonic(), user)
        return token

    def record_failed_login(self, username: str, reason: str, ip: str | None, ua: str | None) -> None:
        """A rejected sign-in (wrong password, unknown user, locked account) in the login history."""
        uname = username.strip().lower()[:64]
        now = utcnow()
        with self.db.session() as ses:
            user = ses.scalar(select(User).where(User.username == uname))
            ses.add(LoginHistory(
                user_id=user.id if user else None, username=uname, role=user.role if user else None,
                result=reason[:32], login_at=now, login_at_ist=to_ist(now), ip=ip,
                user_agent=(ua or "")[:256] or None,
            ))
            ses.commit()

    def resolve(self, token: str | None, touch: bool = True) -> User | None:
        """The signed-in user of this session token, or None.

        touch=False for automatic background requests (e.g. the header's status check every minute): they
        must not count as activity, or a session left open in a tab would never reach the idle timeout.
        """
        if not token or len(token) > 128:
            return None
        digest = token_digest(token)
        if self.db.remote:
            hit = self._cache.get(digest)
            if hit and time.monotonic() - hit[0] < SESSION_CACHE_TTL_S:
                return hit[1]
        user = self._resolve_db(digest, touch)
        if self.db.remote:
            if user is None:
                self._cache.pop(digest, None)
            else:
                if len(self._cache) > 5000:
                    self._cache.clear()
                self._cache[digest] = (time.monotonic(), user)
        return user

    def _idle_limit(self) -> timedelta | None:
        """The inactivity timeout, or None when it is off (SESSION_IDLE_MINUTES = 0, the default)."""
        mins = self.s.session_idle_minutes
        return timedelta(minutes=mins) if mins > 0 else None

    def _expiry(self, row: SessionRow) -> tuple[datetime, str]:
        """When a session stops being valid, and why: SESSION_ABSOLUTE_HOURS after sign-in, whatever the
        activity, or earlier after inactivity only if an idle timeout is configured."""
        abs_end = _aware(row.created_at) + timedelta(hours=self.s.session_absolute_hours)  # type: ignore[operator]
        idle = self._idle_limit()
        if idle is None:
            return abs_end, LOGOUT_EXPIRED
        idle_end = _aware(row.last_seen_at) + idle  # type: ignore[operator]
        return (idle_end, LOGOUT_IDLE) if idle_end <= abs_end else (abs_end, LOGOUT_EXPIRED)

    def _resolve_db(self, digest: str, touch: bool = True) -> User | None:
        now = utcnow()
        closed: list[LoginHistory] = []
        with self.db.session() as ses:
            # Session and its user in one round trip.
            found = ses.execute(
                select(SessionRow, User).outerjoin(User, User.id == SessionRow.user_id)
                .where(SessionRow.token_digest == digest)
            ).first()
            if found is None:
                return None
            row, user = found
            ends_at, reason = self._expiry(row)
            if now >= ends_at:
                closed = _close_history(ses, [digest], ends_at, reason)
                ses.delete(row)
                ses.commit()
                self._ended(closed)
                return None
            if user is None or not user.is_active:
                closed = _close_history(ses, [digest], now, LOGOUT_REVOKED)
                ses.delete(row)
                ses.commit()
                self._ended(closed)
                return None
            # Activity only matters for an idle timeout; without one, don't spend a write on it.
            if (touch and self._idle_limit() is not None
                    and now - _aware(row.last_seen_at) > timedelta(seconds=60)):  # type: ignore[operator]  # throttle writes
                row.last_seen_at = now
                ses.commit()
            return user

    def revoke(self, token: str | None, reason: str = LOGOUT_SIGNED_OUT) -> bool:
        """End this session (Sign out). True when an open session was actually closed."""
        if not token:
            return False
        digest = token_digest(token)
        self._cache.pop(digest, None)
        with self.db.session() as ses:
            closed = _close_history(ses, [digest], utcnow(), reason)
            gone = ses.execute(delete(SessionRow).where(SessionRow.token_digest == digest)).rowcount
            ses.commit()
        return bool(closed or gone)

    def sign_out(self, token: str | None) -> tuple[User | None, bool]:
        """Sign out: (the session's user, or None if it had already ended; whether an open session was closed).

        Same outcome as resolve(token, touch=False) followed by revoke(token), but in one app-DB session, and
        with no session lookup at all when the session was resolved in the last few seconds (it is cached).
        """
        if not token or len(token) > 128:
            return None, False
        digest = token_digest(token)
        cached = None
        if self.db.remote:
            hit = self._cache.pop(digest, None)
            if hit and time.monotonic() - hit[0] < SESSION_CACHE_TTL_S:
                cached = hit[1]
        else:
            self._cache.pop(digest, None)
        now = utcnow()
        with self.db.session() as ses:
            user = cached
            if user is None:
                found = ses.execute(
                    select(SessionRow, User).outerjoin(User, User.id == SessionRow.user_id)
                    .where(SessionRow.token_digest == digest)
                ).first()
                if found is None:
                    return None, False
                row, user = found
                ends_at, reason = self._expiry(row)
                if now >= ends_at or user is None or not user.is_active:  # already over: not a Sign out
                    if now < ends_at:
                        ends_at, reason = now, LOGOUT_REVOKED
                    closed = _close_history(ses, [digest], ends_at, reason)
                    ses.delete(row)
                    ses.commit()
                    self._ended(closed)
                    return None, False
            closed = _close_history(ses, [digest], now, LOGOUT_SIGNED_OUT)
            gone = ses.execute(delete(SessionRow).where(SessionRow.token_digest == digest)).rowcount
            ses.commit()
        return user, bool(closed or gone)

    def forget_user(self, user_id: int) -> None:
        """Drop this account's cached sessions, so its next request reads the account (role, status) afresh."""
        for k in [k for k, (_, u) in list(self._cache.items()) if u.id == user_id]:
            self._cache.pop(k, None)

    def revoke_all_for_user(self, user_id: int, reason: str = LOGOUT_REVOKED) -> None:
        self.forget_user(user_id)
        with self.db.session() as ses:
            digests = list(ses.scalars(select(SessionRow.token_digest).where(SessionRow.user_id == user_id)))
            closed = _close_history(ses, digests, utcnow(), reason)
            ses.execute(delete(SessionRow).where(SessionRow.user_id == user_id))
            ses.commit()
        self._ended(closed)

    def purge_expired(self, min_interval_s: float = 0) -> int:
        """End sessions that are past their limit, and record when they ended.

        Runs at startup, every SESSION_SWEEP_SECONDS in the background, and before the login history is read,
        so a session whose user simply stopped (browser closed, tab left open) is logged out on time.
        min_interval_s: with the remote app DB, skip the sweep if one ran this recently (the read path).
        Returns how many sessions were closed.
        """
        if min_interval_s and self.db.remote and time.monotonic() - self._last_purge < min_interval_s:
            return 0
        self._last_purge = time.monotonic()
        now = utcnow()
        abs_cutoff = now - timedelta(hours=self.s.session_absolute_hours)
        due = SessionRow.created_at <= abs_cutoff
        idle = self._idle_limit()
        if idle is not None:
            due = due | (SessionRow.last_seen_at <= now - idle)
        closed: list[LoginHistory] = []
        with self.db.session() as ses:
            rows = list(ses.scalars(select(SessionRow).where(due)))
            n = 0
            for row in rows:
                ends_at, reason = self._expiry(row)
                if now < ends_at:  # boundary: not expired yet
                    continue
                closed += _close_history(ses, [row.token_digest], ends_at, reason)
                ses.delete(row)
                self._cache.pop(row.token_digest, None)
                n += 1
            # A history row whose session is gone without being closed (e.g. a session row removed by hand)
            orphans = list(ses.scalars(select(LoginHistory).where(
                LoginHistory.result == "ok", LoginHistory.logout_at.is_(None),
                LoginHistory.logout_reason.is_(None), LoginHistory.session_digest.is_not(None),
                LoginHistory.session_digest.not_in(select(SessionRow.token_digest)))))
            for h in orphans:
                closed += _close_history(ses, [h.session_digest], min(now, _aware(h.login_at) + timedelta(  # type: ignore[arg-type,operator]
                    hours=self.s.session_absolute_hours)), LOGOUT_EXPIRED)
            ses.commit()
        self._ended(closed)
        return n + len(orphans)

    def _ended(self, closed: list[LoginHistory]) -> None:
        """Tell the listener (the audit log) about sessions that ended without a Sign out click."""
        if closed and self.on_session_end is not None:
            try:
                self.on_session_end(closed)
            except Exception:  # never let reporting break sign-in checks
                log.exception("session-end listener failed")


def _close_history(ses, digests: list[str], ended_at: datetime, reason: str) -> list[LoginHistory]:  # noqa: ANN001
    """Set logout time/reason/duration on the still-open history rows of these sessions, and the user's
    c360_users.last_logout_at. Returns the rows it closed."""
    if not digests:
        return []
    # Each open history row with its user, in one round trip (ses.get below then finds the user loaded).
    open_rows = [h for h, _ in ses.execute(
        select(LoginHistory, User).outerjoin(User, User.id == LoginHistory.user_id)
        .where(LoginHistory.session_digest.in_(digests), LoginHistory.logout_at.is_(None))).all()]
    for h in open_rows:
        end = max(ended_at, _aware(h.login_at))  # type: ignore[type-var]
        h.logout_at = end
        h.logout_at_ist = to_ist(end)
        h.logout_reason = reason
        h.duration_s = int((end - _aware(h.login_at)).total_seconds())  # type: ignore[operator]
        user = ses.get(User, h.user_id) if h.user_id is not None else None
        if user is not None and (user.last_logout_at is None or _aware(user.last_logout_at) < end):
            user.last_logout_at = end
    return open_rows
