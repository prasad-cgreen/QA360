"""TL names on the audit form: one list shared by every auditor, which auditors can add to and remove from.

Stored in c360_qa_tl_names (app DB). The first time the list is read, an empty table is filled with the
starting list (qa_form.TL_NAMES). Removing a name only hides it, so audits that already name that TL keep it
and adding it again brings it back.

The list is kept in memory for a short while (each read is a round trip to the remote DB); a name that is not
in that copy is checked against the database before a submit is refused, so a name another auditor has just
added is always accepted.
"""
from __future__ import annotations

import re
import threading
import time

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.errors import ApiError
from app.db.appdb import AppDB, QATLName, User, utcnow
from app.services import qa_form

MAX_LEN = 64
# Letters (any language), with single spaces, dots, apostrophes or hyphens between them: "D'Souza", "A. Patil".
_NAME_RE = re.compile(r"[^\W\d_]+(?:(?:[ .'\-]|\. )[^\W\d_]+)*\.?")


def name_key(name: str) -> str:
    """Spacing and case don't make a different TL: "umesh  SALUNKHE" == "Umesh Salunkhe"."""
    return " ".join(str(name).split()).casefold()


def clean_name(raw: str) -> str:
    """A new TL name as it will be shown, or ApiError 400 if it isn't a plausible name."""
    s = " ".join(str(raw or "").split())
    if len(s) < 2:
        raise ApiError(400, "invalid_query", "Type the TL's name (at least 2 letters).", field="name")
    if len(s) > MAX_LEN:
        raise ApiError(400, "invalid_query", f"A TL name may be at most {MAX_LEN} characters.", field="name")
    if not _NAME_RE.fullmatch(s):
        raise ApiError(400, "invalid_query", "Use letters only (spaces, dots, ' and - are fine between them).",
                       field="name")
    # Typed all in lower or upper case: make it "Title Case". Otherwise keep the auditor's spelling (McKenzie),
    # only starting every word with a capital ("Rohit sarkar" -> "Rohit Sarkar").
    if s.islower() or s.isupper():
        return re.sub(r"[^\W\d_]+", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), s)
    return " ".join(w[:1].upper() + w[1:] for w in s.split(" "))


class TLNames:
    CACHE_TTL_S = 60.0

    def __init__(self, db: AppDB) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._cache: tuple[float, list[str]] | None = None

    # ------------------------------------------------------------------ read --
    def names(self, fresh: bool = False) -> list[str]:
        """The TL names on the list, A to Z."""
        hit = self._cache
        if not fresh and hit and time.monotonic() - hit[0] < self.CACHE_TTL_S:
            return list(hit[1])
        with self.db.session() as ses:
            rows = list(ses.scalars(select(QATLName)))
            if not rows:  # first use: the starting list
                self._seed(ses)
                rows = list(ses.scalars(select(QATLName)))
        names = sorted((r.name for r in rows if r.is_active), key=str.casefold)
        self._cache = (time.monotonic(), names)
        return list(names)

    def _seed(self, ses) -> None:  # noqa: ANN001
        now = utcnow()
        try:
            for n in qa_form.TL_NAMES:
                ses.add(QATLName(name=n, name_key=name_key(n), is_active=True, added_by=None, created_at=now))
            ses.commit()
        except IntegrityError:  # another worker seeded it at the same moment
            ses.rollback()

    def resolve(self, name: str) -> str | None:
        """The name as it appears on the list, for any spacing/case variant; None if it isn't on the list."""
        want = name_key(name or "")
        if not want:
            return None
        for fresh in (False, True):  # a miss is re-checked against the database (added by someone else just now)
            found = next((n for n in self.names(fresh=fresh) if name_key(n) == want), None)
            if found is not None:
                return found
        return None

    # ----------------------------------------------------------------- write --
    def add(self, user: User, raw: str) -> tuple[str, bool]:
        """Put a name on the list. Returns (the name as listed, whether it was new or brought back)."""
        name = clean_name(raw)
        key = name_key(name)
        self.names()  # makes sure the starting list exists first
        with self._lock, self.db.session() as ses:
            row = ses.scalar(select(QATLName).where(QATLName.name_key == key))
            if row is not None and row.is_active:
                return row.name, False
            if row is not None:  # removed earlier: bring it back, with the spelling just typed
                row.name, row.is_active, row.removed_by, row.removed_at = name, True, None, None
                row.added_by, row.created_at = user.username, utcnow()
            else:
                ses.add(QATLName(name=name, name_key=key, is_active=True, added_by=user.username, created_at=utcnow()))
            try:
                ses.commit()
            except IntegrityError:  # the same name added by someone else at the same moment
                ses.rollback()
                self._cache = None
                return self.resolve(name) or name, False
        self._cache = None
        return name, True

    def remove(self, user: User, raw: str) -> str:
        """Take a name off the list (old audits keep it). Returns the name removed."""
        key = name_key(raw)
        with self._lock, self.db.session() as ses:
            row = ses.scalar(select(QATLName).where(QATLName.name_key == key, QATLName.is_active.is_(True)))
            if row is None:
                raise ApiError(404, "not_found", "That TL name isn't on the list (maybe someone already removed it).")
            left = ses.scalar(select(func.count()).select_from(QATLName).where(QATLName.is_active.is_(True)))
            if (left or 0) <= 1:
                raise ApiError(400, "invalid_query", "Keep at least one TL name on the list.", field="name")
            row.is_active, row.removed_by, row.removed_at = False, user.username, utcnow()
            ses.commit()
            removed = row.name
        self._cache = None
        return removed
