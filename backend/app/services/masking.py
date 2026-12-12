"""Server-side masking of PII according to the caller's permissions."""
from __future__ import annotations

import re
from typing import Any

# PII classes masked for users WITHOUT the `view_pii` permission.
MASKED_CLASSES = {"phone", "email", "address", "id"}


def mask_phone(v: str) -> str:
    digits = re.sub(r"\D", "", v)
    if len(digits) < 6:
        return "X" * len(digits)
    national = digits[-10:] if len(digits) >= 10 else digits
    return national[:2] + "X" * (len(national) - 5) + national[-3:]


def mask_email(v: str) -> str:
    if "@" not in v:
        return "***"
    local, _, domain = v.partition("@")
    return (local[:1] or "*") + "***@" + domain


def mask_address(v: str) -> str:
    # Keep only the last component (usually city/state/PIN), hide street-level detail.
    parts = [p.strip() for p in re.split(r"[,\n]", v) if p.strip()]
    tail = parts[-1] if parts else ""
    tail = re.sub(r"\d", "X", tail[:-6]) + tail[-6:] if len(tail) > 6 else tail
    return "***, " + tail if tail else "***"


def mask_id(v: str) -> str:
    return "X" * max(len(v) - 4, 0) + v[-4:]


def mask_name(v: str) -> str:
    return " ".join((w[:1] + "***") if i == 0 and len(w) > 1 else w for i, w in enumerate(v.split()))


_MASKERS = {"phone": mask_phone, "email": mask_email, "address": mask_address, "id": mask_id, "name": mask_name}


def mask_value(value: Any, pii: str | None, can_view_pii: bool) -> Any:
    if value is None or pii is None or can_view_pii or pii not in MASKED_CLASSES:
        return value
    return _MASKERS[pii](str(value))
