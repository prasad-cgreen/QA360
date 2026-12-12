"""Sign-in / sign-out history (c360_login_history) and per-day counts, for the Audit Log page.

Every number is computed from the table's rows at request time; nothing is cached or synthesised.
Days are India dates: logins count on the day of login_at_ist, logouts on the day of logout_at_ist.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import and_, func, or_, select

from app.db.appdb import LOGOUT_NOT_TRACKED, LOGOUT_SIGNED_OUT, AppDB, AuditLog, LoginHistory, SessionRow, to_ist

SOURCE = "c360_login_history"


def _utc(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def _day(v) -> str | None:  # noqa: ANN001
    if v is None:
        return None
    if isinstance(v, str):
        return v[:10]
    return v.date().isoformat() if isinstance(v, datetime) else v.isoformat()


def row_payload(h: LoginHistory) -> dict:
    active = h.result == "ok" and h.logout_at is None and h.logout_reason is None
    return {
        "id": h.id, "username": h.username, "role": h.role, "result": h.result,
        "login_at": _iso_utc(h.login_at), "logout_at": _iso_utc(h.logout_at),
        "logout_reason": h.logout_reason, "duration_s": h.duration_s, "ip": h.ip, "active": active,
    }


def history(db: AppDB, *, username: str | None, start: date | None, end: date | None,
            page: int, page_size: int) -> dict:
    """Sign-ins in [start, end] (India dates of login), newest first, plus daily counts for the range."""
    uname = username.strip().lower() if username else None
    lo = datetime.combine(start, time.min) if start else None
    hi = datetime.combine(end + timedelta(days=1), time.min) if end else None

    def in_range(col):  # noqa: ANN001, ANN202
        conds = []
        if lo is not None:
            conds.append(col >= lo)
        if hi is not None:
            conds.append(col < hi)
        return and_(*conds) if conds else None

    with db.session() as ses:
        base = select(LoginHistory)
        if uname:
            base = base.where(LoginHistory.username == uname)
        login_cond = in_range(LoginHistory.login_at_ist)
        listed = base.where(login_cond) if login_cond is not None else base
        rows = list(ses.scalars(listed.order_by(LoginHistory.login_at.desc(), LoginHistory.id.desc())
                                .limit(page_size + 1).offset((page - 1) * page_size)))
        # Daily counts need logins in range AND logouts in range (a session can end on a later day).
        logout_cond = in_range(LoginHistory.logout_at_ist)
        if login_cond is not None:
            both = base.where(or_(login_cond, logout_cond) if logout_cond is not None else login_cond)
        else:
            both = base
        everything = list(ses.scalars(both))
        tracked_since = ses.scalar(select(func.min(LoginHistory.login_at)).where(LoginHistory.audit_log_id.is_(None)))

    daily: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"logins": 0, "failed_logins": 0, "logouts": 0, "auto_logouts": 0, "active": 0})
    totals = {"logins": 0, "failed_logins": 0, "logouts": 0, "auto_logouts": 0, "active": 0}

    def day_ok(d: str | None) -> bool:
        return d is not None and (start is None or d >= start.isoformat()) and (end is None or d <= end.isoformat())

    for h in everything:
        ld = _day(h.login_at_ist)
        if day_ok(ld):
            k = "logins" if h.result == "ok" else "failed_logins"
            daily[(ld, h.username)][k] += 1  # type: ignore[index]
            totals[k] += 1
            if h.result == "ok" and h.logout_at is None and h.logout_reason is None:
                daily[(ld, h.username)]["active"] += 1  # type: ignore[index]
                totals["active"] += 1
        od = _day(h.logout_at_ist)
        if h.logout_at is not None and day_ok(od):
            k = "logouts" if h.logout_reason == LOGOUT_SIGNED_OUT else "auto_logouts"
            daily[(od, h.username)][k] += 1  # type: ignore[index]
            totals[k] += 1

    return {
        "source": SOURCE,
        "rows": [row_payload(h) for h in rows[:page_size]],
        "page": page, "page_size": page_size, "has_more": len(rows) > page_size,
        "daily": [{"day": d, "username": u, **v} for (d, u), v in sorted(daily.items(), key=lambda kv: (kv[0][0], kv[0][1]), reverse=True)],
        "totals": totals,
        # first sign-in written live (earlier rows were imported from c360_audit_log, without logout times)
        "tracked_since": _iso_utc(tracked_since),
    }


def import_from_audit_log(db: AppDB) -> int:
    """One-off backfill: sign-ins recorded in c360_audit_log before login history existed.

    login -> result "ok", logout_reason "not_tracked" (when it ended was never recorded);
    login_failed -> result = its status. Only audit entries older than the first live history row are
    imported, and each at most once (audit_log_id), so it is safe to re-run.
    """
    with db.session() as ses:
        first_live = ses.scalar(select(func.min(LoginHistory.login_at)).where(LoginHistory.audit_log_id.is_(None)))
        done = set(ses.scalars(select(LoginHistory.audit_log_id).where(LoginHistory.audit_log_id.is_not(None))))
        q = select(AuditLog).where(AuditLog.action.in_(("login", "login_failed"))).order_by(AuditLog.id)
        if first_live is not None:
            q = q.where(AuditLog.ts < first_live)
        # Sessions still open whose sign-in is only in the audit log: link them, so they close normally later.
        linked = set(ses.scalars(select(LoginHistory.session_digest).where(LoginHistory.session_digest.is_not(None))))
        live = [r for r in ses.scalars(select(SessionRow)) if r.token_digest not in linked]
        n = 0
        for a in ses.scalars(q):
            if a.id in done or not a.username:
                continue
            ok = a.action == "login"
            digest = None
            if ok:
                ts = _utc(a.ts)
                match = next((r for r in live if r.user_id == a.user_id
                              and abs((_utc(r.created_at) - ts).total_seconds()) <= 5), None)  # type: ignore[operator]
                if match is not None:
                    live.remove(match)
                    digest = match.token_digest
            ses.add(LoginHistory(
                user_id=a.user_id, username=a.username, role=a.role, result="ok" if ok else (a.status or "failed")[:32],
                session_digest=digest, login_at=a.ts, login_at_ist=to_ist(a.ts),
                logout_reason=LOGOUT_NOT_TRACKED if ok and digest is None else None,
                ip=a.ip, user_agent=a.user_agent, audit_log_id=a.id,
            ))
            n += 1
        ses.commit()
        return n
