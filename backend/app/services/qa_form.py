"""The call-quality audit questionnaire and its scoring.

Source of truth: `Quality_Evaluation_Sheet.xlsx` ("Revised Quality Evaluation Sheet"): six sections, 30
questions, marks summing to 100. Scoring follows the formulas in the QA team's monthly sheet
(`Quality Audit Sheet November Month 26.xlsx`):

    question marks = IF(OR(answer="Y", answer="NA"), assigned marks, 0)
    Total Score    = SUM(question marks)          %  = Total Score / 100
    Grade          = A+ (>= 90%), A (>= 80%), B (>= 70%), C (>= 60%), else D
    Fatal call     = every question scores 0, so Total 0 / 100, 0.00%, grade D (QA team rule, 2026-12-03)

Intent and Capability (Ability) scores are recorded as one of five ranges (the QA team's scoring masters,
shown without their descriptions). Audits saved before 2026-12-03 hold a whole number 1-10; band_for() maps
it to its range.

Question keys are stable identifiers stored with every answer; never rename one (add a new form version).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

FORM_VERSION = "QES-2026-rev1"

Answer = Literal["Y", "N", "NA"]
ANSWERS: tuple[str, ...] = ("Y", "N", "NA")
FULL_MARK_ANSWERS = frozenset({"Y", "NA"})  # N/A counts as met, exactly like the sheet's formula


@dataclass(frozen=True)
class Question:
    key: str
    label: str
    marks: int


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    questions: tuple[Question, ...]
    export_title: str  # the merged header text in the monthly sheet (kept verbatim, typos included)

    @property
    def max_marks(self) -> int:
        return sum(q.marks for q in self.questions)


SECTIONS: tuple[Section, ...] = (
    Section("opening", "Opening", (
        Question("greeting", "Greeting", 3),
        Question("right_party_contact", "Ask for the Customer/Contact Person/Right Party Contact", 3),
        Question("introduce_self", "Introduce Self", 3),
        Question("introduce_company", "Introduce Company", 2),
        Question("call_recorded_etiquette", "Call etiquette - call getting recorded", 2),
        Question("stated_purpose", "Stated purpose of the call", 3),
    ), "   Opening       Marks 16"),
    Section("collection", "Collection Skills/Negotiation Skills", (
        Question("delinquency_reason", "TC captured appropriate reason for delinquent account", 3),
        Question("first_call_resolution", "TC focus on first call resolution", 3),
        Question("probing", "Appropriate probing", 4),
        Question("rebuttals", "Appropriate rebuttals", 4),
        Question("ptp_details", "Captured complete PTP/PU details", 4),
        Question("callback_datetime", "Captured callback date/time", 4),
        Question("informed_amount", "Informed amount", 4),
        Question("rollback_penal_charges", "Pitched rollback/penal charges", 4),
        Question("payment_modes", "Payment modes explained", 4),
        Question("alternative_number", "Alternative number taken", 3),
    ), "                                                     Collection  skills/Neotiation Skils         Marks 37"
       "                                                                                               "),
    Section("product_process", "Product & Process Knowledge", (
        Question("product_knowledge", "Excellent product knowledge", 5),
        Question("correct_information", "Correct & complete information", 4),
        Question("system_usage", "System used effectively", 4),
        Question("dispute_identified", "Dispute identified", 3),
    ), "            Product & Process Knowledge     Marks 16                 "),
    Section("soft_skills", "Soft Skills/Bridging", (
        Question("same_language", "Used same language", 2),
        Question("proper_salutation", "Proper salutation", 2),
        Question("polite_courteous", "Polite/Courteous", 4),
        Question("acknowledged_issue", "Acknowledged customer issue", 3),
        Question("effective_listening", "Effective listening", 4),
        Question("calling_etiquette", "Calling etiquette", 3),
    ), "   Soft Skills/Bridging               Marks 18"),
    Section("closing", "Closing", (
        Question("call_summarization", "Call Summarization", 5),
        Question("appropriate_closing", "Appropriate Closing", 2),
    ), "    Closing     Marks 7"),
    Section("documentation", "Documentation", (
        Question("disposed_correctly", "Disposed call correctly", 3),
        Question("trails_quality", "Quality of trails captured", 3),
    ), "     Documentation   marks 6       "),
)

TOTAL_MARKS = sum(s.max_marks for s in SECTIONS)
# Every question, in sheet order, with its fully qualified key ("section.question").
QUESTIONS: tuple[tuple[Section, Question, str], ...] = tuple(
    (s, q, f"{s.key}.{q.key}") for s in SECTIONS for q in s.questions
)
QUESTION_KEYS: tuple[str, ...] = tuple(k for _, _, k in QUESTIONS)

# Team leaders selectable on an audit: the STARTING list of a new database (c360_qa_tl_names is filled with it
# once; after that auditors add and remove names themselves, see app.services.tl_names). The QA team's list of
# 2026-12-19.
TL_NAMES: tuple[str, ...] = (
    "Girish Bharda", "Daulat Tupere", "Sampat Salve", "Umesh Salunkhe", "Rutik Chaudhari", "Vaibhav Nalavade",
    "Sanket Sawant", "Darshan Kadam", "Akash Hiwale", "Rohit Sarkar", "Kapil Ghag", "Yogesh Sutar",
)

FATAL, NON_FATAL = "Fatal", "Non-Fatal"
SCORE_BANDS: tuple[str, ...] = ("9.0–10.0", "7.0–8.9", "5.0–6.9", "3.0–4.9", "1.0–2.9")
_BAND_LOW = {b: Decimal(b.split("–")[0]) for b in SCORE_BANDS}

GRADE_BANDS: tuple[tuple[Decimal, str], ...] = (
    (Decimal("0.9"), "A+"), (Decimal("0.8"), "A"), (Decimal("0.7"), "B"), (Decimal("0.6"), "C"),
)
GRADES: tuple[str, ...] = (*(g for _, g in GRADE_BANDS), "D")  # best first: A+, A, B, C, D

assert TOTAL_MARKS == 100, TOTAL_MARKS  # the sheet's "%" column divides by 100
assert len(QUESTION_KEYS) == len(set(QUESTION_KEYS)) == 30
assert len(TL_NAMES) == len({n.casefold() for n in TL_NAMES})


def normalize_tl(name: str) -> str | None:
    """The canonical TL name for any spacing/case variant, or None if it isn't on the list."""
    want = " ".join(str(name).split()).casefold()
    return next((n for n in TL_NAMES if n.casefold() == want), None)


def band_for(value: object) -> str | None:
    """A score range from a band label (any dash/spacing) or a legacy whole-number score 1-10; None when empty.

    Raises ValueError for anything else.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError("Choose a score range from the list.")
    if isinstance(value, (int, float, Decimal)):
        n = Decimal(str(value))
        if not Decimal(1) <= n <= Decimal(10):
            raise ValueError("Choose a score range from the list.")
        return next(b for b in SCORE_BANDS if n >= _BAND_LOW[b])
    text = "".join(str(value).split()).replace("-", "–").replace("—", "–")
    if text in SCORE_BANDS:
        return text
    if text.isdigit():
        return band_for(int(text))
    raise ValueError("Choose a score range from the list.")


def grade_for(fraction: Decimal) -> str:
    return next((g for limit, g in GRADE_BANDS if fraction >= limit), "D")


@dataclass(frozen=True)
class ScoredAnswer:
    key: str
    section_key: str
    position: int
    question: str
    answer: str
    assigned_marks: int
    obtained_marks: int


@dataclass(frozen=True)
class SectionScore:
    key: str
    title: str
    position: int
    max_marks: int
    obtained_marks: int

    @property
    def percentage(self) -> Decimal:
        return _pct(self.obtained_marks, self.max_marks)


@dataclass(frozen=True)
class Score:
    answers: tuple[ScoredAnswer, ...]
    sections: tuple[SectionScore, ...]
    obtained_marks: int
    max_marks: int
    percentage: Decimal
    grade: str


def _pct(obtained: int, total: int) -> Decimal:
    if total <= 0:
        return Decimal("0.00")
    return (Decimal(obtained) * 100 / Decimal(total)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def score(answers: dict[str, str], fatal: bool = False) -> Score:
    """Score a complete answer set. Raises ValueError naming the first missing/invalid/unknown key.

    A fatal call keeps its answers but every question scores 0 (Total 0 / 100).
    """
    unknown = sorted(set(answers) - set(QUESTION_KEYS))
    if unknown:
        raise ValueError(f"Unknown question: {unknown[0]}")
    scored: list[ScoredAnswer] = []
    for pos, (sec, q, key) in enumerate(QUESTIONS, start=1):
        a = str(answers.get(key) or "").strip().upper().replace("N/A", "NA")
        if a not in ANSWERS:
            raise ValueError(f"Answer every question: \"{q.label}\" ({sec.title}) has no Y / N / N/A.")
        earned = q.marks if a in FULL_MARK_ANSWERS and not fatal else 0
        scored.append(ScoredAnswer(key, sec.key, pos, q.label, a, q.marks, earned))
    sections = tuple(
        SectionScore(s.key, s.title, i, s.max_marks, sum(a.obtained_marks for a in scored if a.section_key == s.key))
        for i, s in enumerate(SECTIONS, start=1)
    )
    obtained = sum(a.obtained_marks for a in scored)
    pct = _pct(obtained, TOTAL_MARKS)
    return Score(tuple(scored), sections, obtained, TOTAL_MARKS, pct, grade_for(pct / 100))


def form_json() -> dict:
    return {
        "version": FORM_VERSION,
        "total_marks": TOTAL_MARKS,
        "answers": [{"value": "Y", "label": "Y"}, {"value": "N", "label": "N"}, {"value": "NA", "label": "N/A"}],
        "full_mark_answers": sorted(FULL_MARK_ANSWERS),
        "sections": [
            {"key": s.key, "title": s.title, "max_marks": s.max_marks,
             "questions": [{"key": f"{s.key}.{q.key}", "label": q.label, "marks": q.marks} for q in s.questions]}
            for s in SECTIONS
        ],
        "grades": [{"min_percentage": float(limit * 100), "grade": g} for limit, g in GRADE_BANDS]
                  + [{"min_percentage": 0.0, "grade": "D"}],
        "tl_names": list(TL_NAMES),
        "score_bands": list(SCORE_BANDS),  # Intent and Capability (Ability) score ranges
        "fatal_options": [NON_FATAL, FATAL],
        "source": "Quality_Evaluation_Sheet.xlsx (Revised Quality Evaluation Sheet)",
    }
