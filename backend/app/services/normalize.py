"""Search input classification and normalization."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.errors import ApiError

_PHONE_CHARS = re.compile(r"^[+\d\s\-().]+$")


@dataclass(frozen=True)
class NormalizedQuery:
    type: str  # phone | loan
    canonical: str  # national number for phones, upper-cased for loans
    variants: tuple[str, ...]  # exact values to match against the stored data


def phone_variants(national: str, cc: str) -> tuple[str, ...]:
    """Formats a phone number is commonly stored in. Matching is exact on each (index friendly)."""
    return (national, f"0{national}", f"{cc}{national}", f"+{cc}{national}", f"+{cc} {national}", f"{cc}-{national}")


def normalize_phone(raw: str, cc: str, length: int) -> str | None:
    if not _PHONE_CHARS.match(raw.strip()):
        return None
    digits = re.sub(r"\D", "", raw)
    if len(digits) == length + len(cc) and digits.startswith(cc):
        digits = digits[len(cc):]
    elif len(digits) == length + 1 and digits.startswith("0"):
        digits = digits[1:]
    elif len(digits) == length + len(cc) + 2 and digits.startswith("00" + cc):
        digits = digits[len(cc) + 2:]
    if len(digits) != length:
        return None
    if cc == "91" and digits[0] not in "6789":  # Indian mobile numbers start with 6-9
        return None
    return digits


def classify(query: str, type_: str, *, cc: str, length: int, loan_pattern: str) -> NormalizedQuery:
    q = (query or "").strip()
    if not q or len(q) > 40:
        raise ApiError(400, "invalid_query", "Enter a phone number or loan account number.", field="query")

    if type_ in ("phone", "auto"):
        national = normalize_phone(q, cc, length)
        if national:
            return NormalizedQuery("phone", national, phone_variants(national, cc))
        if type_ == "phone":
            raise ApiError(
                400, "invalid_query", f"Enter a valid {length}-digit mobile number (country code optional).", field="query"
            )

    loan = re.sub(r"\s+", "", q)
    if re.fullmatch(loan_pattern, loan):
        # Match as typed AND upper-cased; account numbers are usually stored upper-case.
        variants = tuple(dict.fromkeys([loan, loan.upper()]))
        return NormalizedQuery("loan", loan.upper(), variants)
    raise ApiError(
        400, "invalid_query",
        "That doesn't look like a phone number or loan account number. Check the value and try again.",
        field="query",
    )
