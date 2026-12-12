"""Append-only audit trail of authentication, searches and record access.

With a local SQLite app DB every entry is written synchronously. With the remote MySQL app DB
(cgreeninternalworkdb over the SSH bastion, ~0.45 s per round trip) entries are queued and written
by a background thread in small batches, so requests don't wait on the bastion; `flush()` runs on
shutdown and before the audit log is read. Quota counts are cached and topped up in memory.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from datetime import timedelta

from sqlalchemy import func, select

from app.core.logging import request_id_var
from app.db.appdb import AppDB, AuditLog, User, utcnow

log = logging.getLogger("audit")

COUNT_CACHE_TTL_S = 300
BATCH = 100
MAX_ATTEMPTS = 5


class AuditService:
    def __init__(self, appdb: AppDB) -> None:
        self.db = appdb
        self._async = appdb.remote
        self._q: queue.Queue[AuditLog] = queue.Queue()
        self._recent: deque[tuple[int | None, str, float]] = deque(maxlen=50_000)  # (user_id, action, monotonic)
        self._counts: dict[tuple[int, tuple[str, ...]], tuple[float, int]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if self._async:
            self._thread = threading.Thread(target=self._worker, name="audit-writer", daemon=True)
            self._thread.start()

    # --------------------------------------------------------------- writes --
    def record(
        self,
        action: str,
        *,
        user: User | None = None,
        username: str | None = None,
        status: str = "ok",
        detail: str | None = None,
        query_hash: str | None = None,
        target: str | None = None,
        result_count: int | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        entry = AuditLog(
            ts=utcnow(),  # stamped now, even if written a moment later
            user_id=user.id if user else None,
            username=user.username if user else (username[:64] if username else None),
            role=user.role if user else None,
            action=action,
            status=status,
            detail=detail,
            query_hash=query_hash,
            target=target,
            result_count=result_count,
            ip=ip,
            user_agent=(user_agent or "")[:256] or None,
            request_id=request_id_var.get(),
        )
        self._recent.append((entry.user_id, action, time.monotonic()))
        if self._async:
            self._q.put(entry)
            return
        try:
            with self.db.session() as ses:
                ses.add(entry)
                ses.commit()
        except Exception:
            # Audit failure must be loud. Callers that need guaranteed auditing check before serving data.
            log.exception("AUDIT WRITE FAILED action=%s", action)
            raise

    def _worker(self) -> None:
        while not self._stop.is_set() or not self._q.empty():
            try:
                first = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            batch = [first]
            while len(batch) < BATCH:
                try:
                    batch.append(self._q.get_nowait())
                except queue.Empty:
                    break
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    with self.db.session() as ses:
                        ses.add_all(batch)
                        ses.commit()
                    break
                except Exception:
                    log.exception("AUDIT WRITE FAILED (%d entries, attempt %d/%d)", len(batch), attempt, MAX_ATTEMPTS)
                    if attempt == MAX_ATTEMPTS:
                        for e in batch:
                            log.error("AUDIT ENTRY LOST action=%s user=%s ts=%s detail=%s",
                                      e.action, e.username, e.ts, e.detail)
                    else:
                        time.sleep(min(2 ** attempt, 15))
            for _ in batch:
                self._q.task_done()

    def flush(self, timeout_s: float = 15.0) -> None:
        """Wait until queued entries are written (no-op for the synchronous SQLite mode)."""
        if not self._async:
            return
        deadline = time.monotonic() + timeout_s
        while self._q.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.05)

    def stop(self) -> None:
        self.flush()
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    # ---------------------------------------------------------------- reads --
    def count_recent(self, user_id: int, actions: tuple[str, ...], hours: int = 24) -> int:
        if not self._async:
            return self._count_db(user_id, actions, hours)
        key = (user_id, actions)
        now = time.monotonic()
        hit = self._counts.get(key)
        if hit is None or now - hit[0] >= COUNT_CACHE_TTL_S:
            self.flush()
            hit = (time.monotonic(), self._count_db(user_id, actions, hours))
            self._counts[key] = hit
        since, base = hit
        return base + sum(1 for uid, a, t in list(self._recent) if uid == user_id and a in actions and t >= since)

    def _count_db(self, user_id: int, actions: tuple[str, ...], hours: int) -> int:
        since = utcnow() - timedelta(hours=hours)
        with self.db.session() as ses:
            return ses.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.user_id == user_id, AuditLog.action.in_(actions), AuditLog.ts >= since
                )
            ) or 0

    def list(self, *, page: int, page_size: int, username: str | None, action: str | None) -> tuple[list[AuditLog], bool]:
        self.flush()
        stmt = select(AuditLog).order_by(AuditLog.ts.desc(), AuditLog.id.desc())
        if username:
            stmt = stmt.where(AuditLog.username == username.strip().lower())
        if action:
            stmt = stmt.where(AuditLog.action == action)
        stmt = stmt.limit(page_size + 1).offset((page - 1) * page_size)
        with self.db.session() as ses:
            rows = list(ses.scalars(stmt))
        return rows[:page_size], len(rows) > page_size
