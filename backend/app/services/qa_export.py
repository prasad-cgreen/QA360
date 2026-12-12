"""Excel export of call-quality audits in the QA team's monthly sheet layout.

Based on `Quality Audit Sheet November Month 26.xlsx` (sheet "Sheet1"), with the QA team's later changes:
  * 2026-12-03 AI Disposition (transcriptions.final_disposition) added between Agent and Actual Disposition
  * 2026-12-03 Customer Name, POS Amount (dossier.portfolio_outstanding) and TOS Amount (dossier.loan_amount)
    moved in front of Call Recording; the five columns after "settlement amount" (foreclosure amount,
    part-payment amount, agent pitched the amount, … during the call, verify Loan ID) removed
  * 2026-12-03 Fatal column before Final Call Score: on a "Fatal" audit every question formula gives 0, so the
    sheet's Total / % / Grade match the audit (0 / 100, 0.00%, D); Intent / Capability are score ranges

Columns (letters are derived from the header lists below, never hard-coded):
  A-M     identity: E-Code … Final Feedback, Customer Name, POS, TOS, Call Recording (merged over rows 1-2)
  N-AQ    the 30 questions, under six merged section headers
  AR      Fatal (Fatal / Non-Fatal)
  AS-AV   Final Call Score, Total Score, %, Grade
  AW-BB   Agent / AI / Actual Disposition, Committed date, Intent score, Capability score
  BC      settlement amount (under "Payment received"; kept empty: the audit doesn't capture it)
Per audit, a 4-row block (exactly like the original):
  marks row    assigned marks per question, Final Call Score =SUM(...), Total 100, % =Total/100, grade formula,
               and the disposition/score sub-headers
  answers row  Y / N / NA per question
  data row     agent/call/QA details, per-question formulas
               =IF(UPPER(TRIM(fatal))="FATAL",0,IF(OR(UPPER(TRIM(answer))="Y",UPPER(TRIM(answer))="NA"),marks,0)),
               Final/Total =SUM(questions), % =Total/100 (0.00%), grade, dispositions and scores
  blank row
Colours are the original workbook's theme colours resolved to RGB, so they look the same in any viewer.
"""
from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal
from typing import NamedTuple

from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter

from app.db.appdb import QAAudit
from app.services import qa_form


class ExportRow(NamedTuple):
    audit: QAAudit
    answers: dict[str, str]
    ai_disposition: str | None  # transcriptions.final_disposition, looked up at export time
    pos_amount: Decimal | None  # dossier.portfolio_outstanding
    tos_amount: Decimal | None  # dossier.loan_amount
    intent_score: str | None = None  # score range (legacy 1-10 numbers already mapped to their range)
    capability_score: str | None = None


# Fills (theme colour + tint from the original, resolved)
HEAD_ID = "DCEAF7"      # identity headers      (text 2, +90%)
PEACH = "FBE3D6"        # Opening / PPK / Closing / score headers (accent 2, +80%)
GREY = "D9D9D9"         # Collection / Soft skills (background 1, -15%)
GREY_DOC = "D1D1D1"     # Documentation         (background 2, -10%)
BLUE = "C1E5F5"         # Agent / AI / Actual disposition (accent 4, +80%)
GREEN = "8ED973"        # Committed date / Intent / Capability (accent 6, +40%)
LIGHT = "E8E8E8"        # payment detail headers (background 2)
SCORE = "595959"        # data-row Final Call Score cell (text 1, +35%)
LINK = "467886"
TL_TEXT = "18191B"

SECTION_FILL = {"opening": PEACH, "collection": GREY, "product_process": PEACH, "soft_skills": GREY,
                "closing": PEACH, "documentation": GREY_DOC}

ID_HEADERS = ("E - Code ", "Agent Name", "QA Name ", "Call Date", "Audit Date", "LOAN ID ", "Prosess Name ",
              "TL NAME ", "Final Feedback", "Customer Name ", "POS Amount", "TOS Amount", "Call Recording ")
DATE_COLS = (ID_HEADERS.index("Call Date") + 1, ID_HEADERS.index("Audit Date") + 1)
QA_COL = ID_HEADERS.index("QA Name ") + 1
TL_COL = ID_HEADERS.index("TL NAME ") + 1
AMOUNT_COLS = (ID_HEADERS.index("POS Amount") + 1, ID_HEADERS.index("TOS Amount") + 1)
REC_COL = len(ID_HEADERS)  # Call Recording: last identity column
SUB_HEADERS = ("Agent Disposition", "AI Disposition", "Actual Disposition", "Commited date (if any)", "Intent Score",
               "Capability score")
N_DISP = 3  # the first three are the (blue) disposition columns
DETAIL_HEADERS = ("settlement amount",)
MONEY = "#,##0.00"
GRADE_FORMULA = '=IF({c}>=0.9,"A+",IF({c}>=0.8,"A",IF({c}>=0.7,"B",IF({c}>=0.6,"C","D"))))'

Q_FIRST_COL = REC_COL + 1                              # N
Q_LAST_COL = Q_FIRST_COL + len(qa_form.QUESTIONS) - 1  # AQ
FATAL_COL = Q_LAST_COL + 1                            # AR
FINAL, TOTAL, PCT, GRADE = (FATAL_COL + i for i in range(1, 5))  # AS AT AU AV
SUB_FIRST = GRADE + 1                                  # AW..BB
DETAIL_FIRST = SUB_FIRST + len(SUB_HEADERS)            # BB
L = get_column_letter
assert (L(REC_COL), L(Q_LAST_COL), L(FATAL_COL), L(TOTAL), L(DETAIL_FIRST)) == ("M", "AQ", "AR", "AT", "BC")
FATAL_FILL = "F4B183"   # the Fatal header (accent 2, +40%: a stronger shade of the score headers' peach)


def _widths() -> dict[str, float]:
    """The original's column widths, following each column to its new position."""
    shift = Q_FIRST_COL - 11  # the questions started at K in the original
    original_q_and_scores = {
        "K": 8.7, "L": 52.7, "M": 13.6, "N": 18.6, "O": 33.6, "P": 24.0, "Q": 50.7, "R": 28.6, "S": 19.3, "T": 20.4,
        "U": 32.1, "V": 26.6, "W": 16.7, "X": 28.7, "Y": 25.0, "Z": 24.3, "AA": 27.3, "AB": 29.9, "AC": 22.6,
        "AD": 17.4, "AE": 19.3, "AF": 16.4, "AH": 28.4, "AI": 17.3, "AJ": 16.0, "AK": 18.3, "AL": 18.9, "AM": 21.0,
        "AN": 23.3, "AO": 14.4, "AP": 10.7, "AQ": 7.1, "AR": 6.3}
    out = {"A": 9.7, "B": 33.1, "C": 16.4, "D": 10.4, "F": 22.9, "G": 21.0, "H": 16.3, "I": 15.7,
           "J": 24.7, "K": 14.0, "L": 14.0}  # J-L: Customer Name, POS, TOS (the original's AX/AY widths)
    out |= {L(column_index_from_string(k) + shift + (column_index_from_string(k) >= 41)): w
            for k, w in original_q_and_scores.items()}  # score columns (from AO) also move past Fatal
    out[L(FATAL_COL)] = 11.0
    out |= {L(SUB_FIRST + i): w for i, w in enumerate((17.0, 17.3, 17.3, 21.9, 11.7, 15.1))}
    out[L(DETAIL_FIRST)] = 17.0
    return out


_thin = Side(style="thin")
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)
CENTER = Alignment(horizontal="center")
CENTER_MID = Alignment(horizontal="center", vertical="center")
CENTER_WRAP = Alignment(horizontal="center", vertical="center", wrap_text=True)
CALIBRI = Font(name="Calibri", size=11)
CALIBRI_B = Font(name="Calibri", size=11, bold=True)
APTOS = Font(name="Aptos Narrow", size=11)


def _fill(rgb: str) -> PatternFill:
    return PatternFill("solid", fgColor=rgb)


def _put(ws, row: int, col: int, value=None, *, font=CALIBRI, fill: str | None = None, border=True,  # noqa: ANN001
         align: Alignment | None = CENTER, fmt: str | None = None):  # noqa: ANN202
    c = ws.cell(row=row, column=col)
    if value is not None:
        c.value = value
    c.font = font
    if fill:
        c.fill = _fill(fill)
    if border:
        c.border = BORDER
    if align is not None:
        c.alignment = align
    if fmt:
        c.number_format = fmt
    return c


def _spaced(band: str | None) -> str | None:
    """A score range as the QA sheet writes it: "3.0–4.9" → "3.0 – 4.9" (stored and shown in the app unspaced)."""
    return band.replace("–", " – ") if band else band


def _write_headers(ws) -> None:  # noqa: ANN001
    for col, title in enumerate(ID_HEADERS, start=1):
        _put(ws, 1, col, title, font=CALIBRI_B, fill=HEAD_ID, align=CENTER_MID)
        _put(ws, 2, col, font=APTOS, align=None)
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    col = Q_FIRST_COL
    for sec in qa_form.SECTIONS:
        start = col
        for q in sec.questions:
            _put(ws, 2, col, q.label, fill=SECTION_FILL[sec.key], align=CENTER_MID)
            col += 1
        _put(ws, 1, start, sec.export_title, font=CALIBRI_B, fill=SECTION_FILL[sec.key])
        for c in range(start + 1, col):
            ws.cell(row=1, column=c).border = BORDER
        ws.merge_cells(start_row=1, start_column=start, end_row=1, end_column=col - 1)
    _put(ws, 1, FATAL_COL, fill=FATAL_FILL)
    _put(ws, 2, FATAL_COL, "Fatal", font=CALIBRI_B, fill=FATAL_FILL, align=CENTER_MID)
    for c, title in zip((FINAL, TOTAL, PCT, GRADE), ("Final Call Score", "Total Score", "%", "Grade"), strict=True):
        _put(ws, 1, c, fill=PEACH)
        _put(ws, 2, c, title, fill=PEACH, align=CENTER_MID)
    for i, title in enumerate(SUB_HEADERS):
        c = SUB_FIRST + i
        _put(ws, 1, c)
        if i < N_DISP:
            _put(ws, 2, c, font=CALIBRI_B if i else CALIBRI, fill=BLUE, align=CENTER_MID if i else CENTER)
        else:
            _put(ws, 2, c, title, font=CALIBRI_B, fill=GREEN, align=CENTER_WRAP)
    ws.cell(row=1, column=DETAIL_FIRST, value="Payment received").font = APTOS
    for i, title in enumerate(DETAIL_HEADERS):
        _put(ws, 2, DETAIL_FIRST + i, title, font=Font(name="Calibri", size=11, bold=True, color="000000"),
             fill=LIGHT, align=CENTER_WRAP)
    ws.row_dimensions[2].height = 30


def _write_block(ws, top: int, row: ExportRow) -> int:  # noqa: ANN001
    """Writes one audit's 4-row block starting at `top`; returns the data row number."""
    audit = row.audit
    marks_r, ans_r, data_r = top, top + 1, top + 2
    k, last = L(Q_FIRST_COL), L(Q_LAST_COL)
    # --- marks row
    for col in range(1, Q_FIRST_COL):
        _put(ws, marks_r, col, fmt="mm-dd-yy" if col in DATE_COLS else None,
             font=Font(name="Calibri", size=11, color=LINK) if col == REC_COL else CALIBRI)
    for i, (sec, q, _key) in enumerate(qa_form.QUESTIONS):
        _put(ws, marks_r, Q_FIRST_COL + i, q.marks, fill=SECTION_FILL[sec.key], align=CENTER_MID)
    _put(ws, marks_r, FATAL_COL, fill=FATAL_FILL, align=CENTER_MID)
    _put(ws, marks_r, FINAL, f"=SUM({k}{marks_r}:{last}{marks_r})", fill=PEACH, align=CENTER_MID)
    _put(ws, marks_r, TOTAL, qa_form.TOTAL_MARKS, fill=PEACH, align=CENTER_MID)
    _put(ws, marks_r, PCT, f"={L(TOTAL)}{marks_r}/100", align=CENTER_MID)
    _put(ws, marks_r, GRADE, GRADE_FORMULA.format(c=f"{L(PCT)}{marks_r}"), align=CENTER_MID)
    for i, title in enumerate(SUB_HEADERS):
        _put(ws, marks_r, SUB_FIRST + i, title, font=CALIBRI_B, fill=BLUE if i < N_DISP else GREEN,
             align=CENTER_MID if 0 < i < N_DISP else CENTER)
    # --- answers row
    for col in range(1, Q_FIRST_COL):
        _put(ws, ans_r, col)
    for i, (_sec, _q, key) in enumerate(qa_form.QUESTIONS):
        _put(ws, ans_r, Q_FIRST_COL + i, row.answers.get(key), align=CENTER_WRAP)
    _put(ws, ans_r, FATAL_COL, align=CENTER_WRAP)
    for col in (FINAL, TOTAL, PCT):
        _put(ws, ans_r, col, 0, align=CENTER_WRAP)
    _put(ws, ans_r, GRADE, align=CENTER_WRAP)
    for i in range(len(SUB_HEADERS)):
        _put(ws, ans_r, SUB_FIRST + i)
    # --- data row
    ident = (audit.employee_id, audit.agent_name, audit.auditor_name, audit.call_date, audit.audit_date,
             audit.account_id, audit.process_name, audit.tl_name, audit.summary, audit.customer_name,
             row.pos_amount, row.tos_amount, audit.recording_url)
    assert len(ident) == len(ID_HEADERS)
    for col, value in enumerate(ident, start=1):
        is_date = isinstance(value, (date, datetime))
        font = CALIBRI if col == QA_COL else Font(name="Calibri", size=11, color=TL_TEXT) if col == TL_COL else APTOS
        fmt = MONEY if col in AMOUNT_COLS else "mm-dd-yy" if is_date or col in DATE_COLS else None
        c = _put(ws, data_r, col, value, font=font, fmt=fmt)
        if col == REC_COL and value:
            c.hyperlink = str(value)
            c.font = Font(name="Aptos Narrow", size=11, color=LINK, underline="single")
    fatal = f"${L(FATAL_COL)}${data_r}"
    _put(ws, data_r, FATAL_COL, qa_form.FATAL if audit.fatal else qa_form.NON_FATAL, font=APTOS,
         align=CENTER_WRAP)
    for i in range(len(qa_form.QUESTIONS)):
        col = L(Q_FIRST_COL + i)
        a, m = f"{col}{ans_r}", f"{col}{marks_r}"
        _put(ws, data_r, Q_FIRST_COL + i,
             f'=IF(UPPER(TRIM({fatal}))="FATAL",0,IF(OR(UPPER(TRIM({a}))="Y",UPPER(TRIM({a}))="NA"),{m},0))',
             align=CENTER_WRAP)
    total = f"=SUM({k}{data_r}:{last}{data_r})"
    _put(ws, data_r, FINAL, total, fill=SCORE, align=CENTER_WRAP)
    _put(ws, data_r, TOTAL, total, align=CENTER_WRAP)
    _put(ws, data_r, PCT, f"={L(TOTAL)}{data_r}/100", align=CENTER_WRAP, fmt="0.00%")
    _put(ws, data_r, GRADE, GRADE_FORMULA.format(c=f"{L(PCT)}{data_r}"), align=CENTER_WRAP)
    _put(ws, data_r, SUB_FIRST, audit.agent_disposition, font=APTOS)
    _put(ws, data_r, SUB_FIRST + 1, row.ai_disposition, font=APTOS)
    _put(ws, data_r, SUB_FIRST + 2, audit.actual_disposition, font=APTOS)
    _put(ws, data_r, SUB_FIRST + 3, audit.committed_date, fmt="mm-dd-yy" if audit.committed_date else None)
    _put(ws, data_r, SUB_FIRST + 4, _spaced(row.intent_score), align=CENTER_WRAP)  # e.g. "7.0 – 8.9"
    _put(ws, data_r, SUB_FIRST + 5, _spaced(row.capability_score), align=CENTER_WRAP)
    return data_r


def build_workbook(rows: list[ExportRow]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    _write_headers(ws)
    for letter, width in _widths().items():
        ws.column_dimensions[letter].width = width
    data_rows = [_write_block(ws, 3 + 4 * i, row) for i, row in enumerate(rows)]
    if data_rows:
        # The original's 3-colour scale (red → yellow → green) on the score cells, across all audits.
        ws.conditional_formatting.add(
            " ".join(f"{L(FINAL)}{r}:{L(TOTAL)}{r}" for r in data_rows),
            ColorScaleRule(start_type="min", start_color="F8696B", mid_type="percentile", mid_value=50,
                           mid_color="FFEB84", end_type="max", end_color="63BE7B"),
        )
    ws.freeze_panes = "A3"  # keep the two header rows visible
    wb.calculation.fullCalcOnLoad = True  # formulas are evaluated when the file is opened
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
