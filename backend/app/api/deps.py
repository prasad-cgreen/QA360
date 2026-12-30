from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from fastapi import Depends, Request

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.ratelimit import SlidingWindowLimiter
from app.core.security import QA_ADMIN_ROLE, SUPER_ADMIN_ROLE, RefSigner, permissions_for
from app.datasource.base import DataSource
from app.db.appdb import AppDB, User
from app.services.audit import AuditService
from app.services.auth import AuthService
from app.services.calls import CallsService
from app.services.qa360 import QA360Service
from app.services.qa import QAService


@dataclass
class Container:
    settings: Settings
    appdb: AppDB
    auth: AuthService
    audit: AuditService
    limiter: SlidingWindowLimiter
    signer: RefSigner
    ds: DataSource
    c360: QA360Service
    calls: CallsService
    qa: QAService


BACKGROUND_HEADER = "x-c360-background"


def get_container(request: Request) -> Container:
    return request.app.state.container


def _ip_only(value: str) -> str | None:
    """An IP address from a forwarded-for entry, without a port ("1.2.3.4:5678" and "[::1]:443" are sent by some
    proxies, e.g. IIS ARR). None if it isn't an IP address: a port that changes per connection, or a made-up
    value, must never become a fresh rate-limit key."""
    v = value.strip()
    if v.startswith("[") and "]" in v:  # [IPv6]:port
        v = v[1:v.index("]")]
    elif v.count(":") == 1:  # IPv4:port (a bare IPv6 address has several colons)
        v = v.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        return None


def client_ip(request: Request, settings: Settings) -> str | None:
    """The client's IP address, as used for per-IP rate limits and the audit log.

    TRUSTED_PROXY_COUNT = n > 0: the address the n-th proxy from the right recorded in X-Forwarded-For, i.e.
    the one written by our own outermost proxy (the bundled nginx overwrites the header, so n = 1). Entries
    to the left of that were written by the client and are never trusted.
    """
    if settings.trusted_proxy_count > 0:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if len(parts) >= settings.trusted_proxy_count:
                ip = _ip_only(parts[-settings.trusted_proxy_count])
                if ip:
                    return ip
    return request.client.host if request.client else None


def login_key(portal: str, username: str) -> str:
    return f"login-fail:{portal}:{username.strip().lower()[:64]}"


def check_login_attempt(c: Container, portal: str, username: str, ip: str | None, ip_limit: int) -> None:
    """Throttle sign-in BEFORE any password is checked (so a blocked attempt costs no bcrypt/scrypt work and
    no query against the Customer360 users table):

      * per IP: `ip_limit` attempts a minute, whatever the outcome;
      * per username: LOGIN_MAX_FAILURES failed attempts within LOGIN_LOCKOUT_MINUTES. Kept in memory and
        applied to every username, including employee codes that have never signed in (they have no
        c360_users row yet, so the account lockout stored there can't cover them) and names that don't
        exist, which get exactly the same answer, so the response reveals nothing about which accounts exist.
    """
    retry = c.limiter.hit(f"{portal}-login-ip:{ip}", ip_limit, 60)
    if retry:
        raise ApiError(429, "rate_limited", "Too many sign-in attempts. Please wait and try again.", retry_after=retry)
    s = c.settings
    retry = c.limiter.blocked(login_key(portal, username), s.login_max_failures, s.login_lockout_minutes * 60)
    if retry:
        mins = max(1, -(-retry // 60))
        raise ApiError(429, "account_locked", f"Too many failed attempts. Try again in about {mins} minute(s).",
                       retry_after=retry)


def record_login_result(c: Container, portal: str, username: str, error: ApiError | None) -> None:
    """After authenticate(): a wrong password counts towards the username's limit; a success clears it."""
    key = login_key(portal, username)
    if error is None:
        c.limiter.clear(key)
    elif error.status == 401 and error.code == "invalid_credentials":
        c.limiter.record(key, c.settings.login_lockout_minutes * 60)


def current_user(request: Request, c: Container = Depends(get_container)) -> User:
    token = request.cookies.get(c.settings.session_cookie_name)
    # Automatic requests (the status check every minute) say so; they must not keep an idle session alive.
    user = c.auth.resolve(token, touch=request.headers.get(BACKGROUND_HEADER) != "1")
    if user is not None and user.role == SUPER_ADMIN_ROLE:  # portal accounts never use the regular app
        user = None
    if user is None:
        raise ApiError(401, "unauthenticated", "Your session has expired. Please sign in again.")
    request.state.user = user
    return user


def current_superadmin(request: Request, c: Container = Depends(get_container)) -> User:
    """The signed-in Super Admin of the portal (its own cookie), else 401. Regular sessions never qualify."""
    token = request.cookies.get(c.settings.superadmin_cookie_name)
    user = c.auth.resolve(token, touch=request.headers.get(BACKGROUND_HEADER) != "1")
    if user is None or user.role != SUPER_ADMIN_ROLE:
        if user is not None:
            c.audit.record("access_denied", user=user, status="denied", detail=f"not a super admin: {request.url.path}",
                           ip=client_ip(request, c.settings), user_agent=request.headers.get("user-agent"))
        raise ApiError(401, "unauthenticated", "Please sign in to the Super Admin portal.")
    request.state.user = user
    return user


def current_qa_admin(request: Request, user: User = Depends(current_user),
                     c: Container = Depends(get_container)) -> User:
    """The QA head, signed in to the regular app: role qa_admin AND listed in QA_ADMIN_EMPLOYEE_CODES or granted in
    the Super Admin portal (so taking either away closes the panel at once, even for a session that is already
    open). Else 403, logged."""
    if user.role != QA_ADMIN_ROLE or user.username.lower() not in c.auth.qa_admins.codes():
        c.audit.record("access_denied", user=user, status="denied", detail=f"not a QA admin: {request.url.path}",
                       ip=client_ip(request, c.settings), user_agent=request.headers.get("user-agent"))
        raise ApiError(403, "forbidden", "Only the head of the QA team can open the QA Admin panel.")
    return user


def require(permission: str):
    def _dep(request: Request, user: User = Depends(current_user), c: Container = Depends(get_container)) -> User:
        if permission not in permissions_for(user.role):
            c.audit.record("access_denied", user=user, status="denied", detail=f"needs {permission}: {request.url.path}",
                           ip=client_ip(request, c.settings), user_agent=request.headers.get("user-agent"))
            raise ApiError(403, "forbidden", "You don't have permission to do that.")
        return user
    return _dep


def user_payload(user: User) -> dict:
    return {"username": user.username, "display_name": user.display_name, "role": user.role,
            "permissions": sorted(permissions_for(user.role))}
