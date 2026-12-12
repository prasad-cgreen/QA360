from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Request

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.ratelimit import SlidingWindowLimiter
from app.core.security import SUPER_ADMIN_ROLE, RefSigner, permissions_for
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


def client_ip(request: Request, settings: Settings) -> str | None:
    if settings.trusted_proxy_count > 0:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if len(parts) >= settings.trusted_proxy_count:
                return parts[-settings.trusted_proxy_count][:64]
    return request.client.host if request.client else None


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
