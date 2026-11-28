"""Whole-school, day-wise timetable review workbook: build (export) and parse (upload).

Visible day sheets: periods down, class-sections across, each lesson cell a dropdown of the
section's allowed lessons ("Subject · Teacher (Tnn) · Room [Lnn]") plus FREE / UNASSIGNED.
Hidden, signed sheets (_meta, _codes, _options) carry the stable ids needed to map cells back.
"""
import hashlib
import hmac
import io
import json
import re
import zipfile

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

FORMAT = "schoolos.timetable-review"
FORMAT_VERSION = "1"
FREE, UNASSIGNED, BREAK, NA, CLOSED = "FREE", "UNASSIGNED", "BREAK", "—", "CLOSED (HALF DAY)"
MAX_BYTES = 5 * 1024 * 1024
MAX_UNZIPPED = 60 * 1024 * 1024
DAY_NAMES = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
             "sat": "Saturday", "sun": "Sunday"}
PALETTE = ["FDE68A", "BFDBFE", "BBF7D0", "FBCFE8", "DDD6FE", "FED7AA", "A5F3FC", "FECACA", "D9F99D", "E9D5FF",
           "C7D2FE", "FDBA74", "99F6E4", "F5D0FE", "FEF08A", "BAE6FD", "86EFAC", "FCA5A5", "C4B5FD", "FDE047",
           "67E8F9", "F9A8D4", "BEF264", "A7F3D0"]
FIRST_ROW = 5
CODE_RE = re.compile(r"\[(L\d+)\]\s*$")


class WorkbookError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def teacher_colours(teacher_ids: list[str]) -> dict[str, str]:
    return {t: PALETTE[i % len(PALETTE)] for i, t in enumerate(teacher_ids)}


def fingerprint(slots: list[dict], free: dict, unassigned: dict) -> str:
    rows = sorted((s["section_id"], s["weekday"], int(s["period_no"]), s.get("subject_id") or "", s.get("teacher_user_id") or "",
                   s.get("room_id") or "", s.get("label") or "") for s in slots)
    marks = {"f": {k: sorted(v) for k, v in sorted(free.items()) if v}, "u": {k: sorted(v) for k, v in sorted(unassigned.items()) if v}}
    return hashlib.sha256(json.dumps([rows, marks]).encode()).hexdigest()


def _sign(secret: str, meta: dict) -> str:
    body = json.dumps({k: v for k, v in sorted(meta.items()) if k != "signature"}, sort_keys=True)
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def option_label(o: dict) -> str:
    return f"{o['subject']} · {o['teacher']} ({o['tcode']}) · {o['room'] or 'No room'} [{o['code']}]"


def build(ctx: dict, secret: str) -> bytes:
    """ctx: school, academic_year, version_label, status, exported_at, exported_by, meta (ids), days, periods
    [{period_no,label,time}], sections [{id,name,periods:{pno:{is_break}}}], cells {(sid,day,pno): option|None},
    free {sid:set}, unassigned {sid:set}, options {sid:[option]}, teachers [{id,name,tcode,colour}]."""
    wb = Workbook()
    about = wb.active; about.title = "About"
    head = Font(bold=True, color="FFFFFF"); head_fill = PatternFill("solid", fgColor="1F2937")
    thin = Side(style="thin", color="9CA3AF"); border = Border(left=thin, right=thin, top=thin, bottom=thin)
    status_txt = ctx["status"].upper()
    meta_line = f"{ctx['school']} · Academic year {ctx['academic_year']} · {ctx['version_label']} · {status_txt} · exported {ctx['exported_at']}"
    lines = [ctx["school"], f"Academic year: {ctx['academic_year']}", f"Timetable: {ctx['version_label']} ({status_txt})",
             f"Exported: {ctx['exported_at']} by {ctx['exported_by']}", "",
             "How to review:", "1. Open a day sheet. Each column is a class-section, each row a period.",
             "2. Click a lesson cell and pick a lesson from its dropdown, or FREE (no lesson, intended) or UNASSIGNED (a gap still to fill).",
             "3. To remove a lesson pick FREE or UNASSIGNED. A blank cell is treated as UNCHANGED and never deletes a lesson.",
             "4. BREAK, — (not part of that class's bell) and CLOSED (HALF DAY) cells are locked. Half-day sheets end at the configured last period.",
             "5. Save as .xlsx and upload it in School OS → Timetable → Excel review. Uploading never publishes.",
             "Do not rename sheets, insert/delete rows or columns, or edit the hidden sheets — the upload will be rejected.",
             "Cell colours follow the teacher (see Teachers sheet) and update when you pick another lesson."]
    for i, line in enumerate(lines, start=1):
        c = about.cell(row=i, column=1, value=line)
        if i == 1: c.font = Font(bold=True, size=14)
    about.column_dimensions["A"].width = 120

    leg = wb.create_sheet("Teachers")
    leg.append(["Code", "Teacher", "Colour"])
    for c in leg[1]: c.font = head; c.fill = head_fill
    for t in ctx["teachers"]:
        leg.append([t["tcode"], t["name"], ""])
        leg.cell(row=leg.max_row, column=3).fill = PatternFill("solid", fgColor=t["colour"])
    leg.column_dimensions["B"].width = 32
    leg.freeze_panes = "A2"

    opt_ws = wb.create_sheet("_options")
    codes_ws = wb.create_sheet("_codes")
    codes_ws.append(["code", "section_id", "subject_id", "teacher_user_id", "room_id", "label"])
    ranges: dict[str, str] = {}
    code_rows = []
    for ci, sec in enumerate(ctx["sections"], start=1):
        col = get_column_letter(ci)
        opt_ws.cell(row=1, column=ci, value=sec["id"])
        labels = [FREE, UNASSIGNED] + [option_label(o) for o in ctx["options"][sec["id"]]]
        for ri, lab in enumerate(labels, start=2):
            opt_ws.cell(row=ri, column=ci, value=lab)
        ranges[sec["id"]] = f"'_options'!${col}$2:${col}${len(labels) + 1}"
        for o in ctx["options"][sec["id"]]:
            row = [o["code"], sec["id"], o.get("subject_id") or "", o.get("teacher_user_id") or "", o.get("room_id") or "", o.get("label") or ""]
            codes_ws.append(row); code_rows.append(row)

    break_fill = PatternFill("solid", fgColor="E5E7EB"); na_fill = PatternFill("solid", fgColor="F3F4F6")
    closed_fill = PatternFill("solid", fgColor="D1D5DB")
    cutoffs, half_missing = ctx.get("cutoffs") or {}, ctx.get("half_missing") or []
    sec_cols = {sec["id"]: 3 + i for i, sec in enumerate(ctx["sections"])}
    period_rows = {p["period_no"]: FIRST_ROW + i for i, p in enumerate(ctx["periods"])}
    for day in ctx["days"]:
        ws = wb.create_sheet(DAY_NAMES[day])
        short = (f" — HALF DAY: lessons end after {next((p['label'] for p in ctx['periods'] if p['period_no'] == cutoffs[day]), 'P' + str(cutoffs[day]))}, later periods CLOSED" if day in cutoffs
                 else " — HALF DAY: last teaching period NOT CONFIGURED (set it in School calendar)" if day in half_missing else "")
        ws.cell(row=1, column=1, value=f"{DAY_NAMES[day]} — whole-school timetable{short}").font = Font(bold=True, size=13, color="B91C1C" if short else None)
        ws.cell(row=2, column=1, value=meta_line).font = Font(italic=True, size=9)
        ws.cell(row=4, column=1, value="Period"); ws.cell(row=4, column=2, value="Time")
        for sec in ctx["sections"]:
            ws.cell(row=4, column=sec_cols[sec["id"]], value=sec["name"])
        for c in ws[4]:
            c.font = head; c.fill = head_fill; c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = border
        ws.column_dimensions["A"].width = 10; ws.column_dimensions["B"].width = 13
        for sec in ctx["sections"]:
            ws.column_dimensions[get_column_letter(sec_cols[sec["id"]])].width = 30
        for p in ctx["periods"]:
            r = period_rows[p["period_no"]]
            ws.cell(row=r, column=1, value=p["label"]).font = Font(bold=True)
            ws.cell(row=r, column=2, value=p["time"])
            ws.row_dimensions[r].height = 44
            for sec in ctx["sections"]:
                c = ws.cell(row=r, column=sec_cols[sec["id"]])
                c.alignment = Alignment(wrap_text=True, vertical="center"); c.border = border
                sp = sec["periods"].get(p["period_no"])
                if sp is None:
                    c.value = NA; c.fill = na_fill; continue
                if sp.get("is_break"):
                    c.value = BREAK; c.fill = break_fill; c.font = Font(italic=True, color="6B7280"); continue
                if day in cutoffs and p["period_no"] > cutoffs[day]:
                    c.value = CLOSED; c.fill = closed_fill; c.font = Font(italic=True, bold=True, color="374151"); continue
                o = ctx["cells"].get((sec["id"], day, p["period_no"]))
                cell_key = f"{day}-{p['period_no']}"
                c.value = option_label(o) if o else (UNASSIGNED if cell_key in ctx["unassigned"].get(sec["id"], set()) else FREE)
                c.protection = Protection(locked=False)
                dv = DataValidation(type="list", formula1=ranges[sec["id"]], allow_blank=True, showErrorMessage=True,
                                    errorTitle="Pick from the list", error="Choose a lesson, FREE or UNASSIGNED from the dropdown.")
                ws.add_data_validation(dv); dv.add(c)
        if ctx["periods"] and ctx["sections"]:
            area = f"C{FIRST_ROW}:{get_column_letter(2 + len(ctx['sections']))}{FIRST_ROW + len(ctx['periods']) - 1}"
            tl = f"C{FIRST_ROW}"
            ws.conditional_formatting.add(area, FormulaRule(formula=[f'{tl}="{UNASSIGNED}"'], fill=PatternFill("solid", bgColor="FCD34D", fgColor="FCD34D"), font=Font(bold=True, color="92400E")))
            ws.conditional_formatting.add(area, FormulaRule(formula=[f'{tl}="{FREE}"'], fill=PatternFill("solid", bgColor="ECFDF5", fgColor="ECFDF5"), font=Font(color="047857")))
            for t in ctx["teachers"]:
                ws.conditional_formatting.add(area, FormulaRule(formula=[f'ISNUMBER(SEARCH("({t["tcode"]})",{tl}))'],
                                                                fill=PatternFill("solid", bgColor=t["colour"], fgColor=t["colour"])))
        ws.freeze_panes = f"C{FIRST_ROW}"
        ws.protection.sheet = True
        ws.protection.formatColumns = False; ws.protection.formatRows = False; ws.protection.formatCells = False

    flat = wb.create_sheet("Lessons")
    flat.append(["Day", "Period", "Class-section", "Subject", "Teacher", "Room"])
    for c in flat[1]: c.font = head; c.fill = head_fill
    for day in ctx["days"]:
        for p in ctx["periods"]:
            for sec in ctx["sections"]:
                o = ctx["cells"].get((sec["id"], day, p["period_no"]))
                if o:
                    flat.append([DAY_NAMES[day], p["label"], sec["name"], o["subject"], o["teacher"], o["room"] or ""])
    flat.auto_filter.ref = f"A1:F{max(1, flat.max_row)}"
    flat.freeze_panes = "A2"
    for col, w in zip("ABCDEF", (12, 10, 22, 22, 28, 14)):
        flat.column_dimensions[col].width = w

    meta = dict(ctx["meta"]) | {"format": FORMAT, "format_version": FORMAT_VERSION, "exported_at": ctx["exported_at"],
                                "days": ",".join(ctx["days"]),
                                "section_cols": json.dumps({sid: c for sid, c in sec_cols.items()}, sort_keys=True),
                                "period_rows": json.dumps({str(k): v for k, v in period_rows.items()}, sort_keys=True),
                                "codes_sha": hashlib.sha256(json.dumps(code_rows).encode()).hexdigest()}
    meta["signature"] = _sign(secret, meta)
    meta_ws = wb.create_sheet("_meta")
    for k, v in meta.items():
        meta_ws.append([k, v])
    for name in ("_options", "_codes", "_meta"):
        wb[name].sheet_state = "veryHidden"
    out = io.BytesIO(); wb.save(out)
    return out.getvalue()


def parse(data: bytes, secret: str) -> dict:
    """Return {meta, codes, cells: {(sid, day, pno): raw string}, refs} or raise WorkbookError."""
    if len(data) > MAX_BYTES:
        raise WorkbookError("file_too_large", "The file is larger than 5 MB")
    if data[:2] != b"PK":
        raise WorkbookError("not_xlsx", "This is not an .xlsx workbook (save it as Excel Workbook .xlsx)")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                raise WorkbookError("file_too_large", "The workbook expands to an unreasonable size")
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except WorkbookError:
        raise
    except Exception:
        raise WorkbookError("malformed", "The workbook could not be read — it may be corrupted or not a real .xlsx")
    if "_meta" not in wb.sheetnames:
        raise WorkbookError("not_review_workbook", "This is not a School OS timetable review workbook (hidden metadata is missing). Download a fresh review workbook.")
    meta = {str(r[0]): ("" if r[1] is None else str(r[1])) for r in wb["_meta"].iter_rows(values_only=True) if r and r[0]}
    if meta.get("format") != FORMAT:
        raise WorkbookError("not_review_workbook", "This is not a School OS timetable review workbook")
    if meta.get("format_version") != FORMAT_VERSION:
        raise WorkbookError("unsupported_version", f"Workbook format v{meta.get('format_version')} is not supported — download a fresh copy")
    if not hmac.compare_digest(meta.get("signature", ""), _sign(secret, meta)):
        raise WorkbookError("tampered", "The workbook's hidden metadata was changed or is not from this system — download a fresh copy")
    code_rows = [list(r[:6]) for r in wb["_codes"].iter_rows(min_row=2, values_only=True) if r and r[0]] if "_codes" in wb.sheetnames else []
    code_rows = [[("" if v is None else str(v)) for v in r] + [""] * (6 - len(r)) for r in code_rows]
    if hashlib.sha256(json.dumps(code_rows).encode()).hexdigest() != meta.get("codes_sha"):
        raise WorkbookError("tampered", "The workbook's lesson list was changed — download a fresh copy")
    codes = {r[0]: {"section_id": r[1], "subject_id": r[2] or None, "teacher_user_id": r[3] or None, "room_id": r[4] or None,
                    "label": r[5] or None} for r in code_rows}
    sec_cols = json.loads(meta["section_cols"]); period_rows = {int(k): v for k, v in json.loads(meta["period_rows"]).items()}
    cells, refs = {}, {}
    for day in meta["days"].split(","):
        name = DAY_NAMES[day]
        if name not in wb.sheetnames:
            raise WorkbookError("structure_changed", f"Sheet '{name}' is missing — sheets must not be renamed or deleted")
        ws = wb[name]
        for sid, col in sec_cols.items():
            for pno, row in period_rows.items():
                v = ws.cell(row=row, column=col).value
                cells[(sid, day, pno)] = "" if v is None else str(v).strip()
                refs[(sid, day, pno)] = f"{name}!{get_column_letter(col)}{row}"
    return {"meta": meta, "codes": codes, "cells": cells, "refs": refs}


def interpret(raw: str, sid: str, codes: dict) -> tuple[str, dict | None]:
    """Map one cell's text to (kind, lesson). kind: blank|free|unassigned|break|na|closed|lesson|unknown."""
    v = raw.strip()
    if not v:
        return "blank", None
    up = v.upper()
    if up in (FREE, UNASSIGNED):
        return up.lower(), None
    if up == BREAK:
        return "break", None
    if up == CLOSED:
        return "closed", None
    if v == NA:
        return "na", None
    m = CODE_RE.search(v)
    if m and m.group(1) in codes:
        c = codes[m.group(1)]
        return "lesson", {"subject_id": c["subject_id"], "teacher_user_id": c["teacher_user_id"], "room_id": c["room_id"],
                          "label": c.get("label"), "from_other_section": c["section_id"] != sid, "code": m.group(1)}
    return "unknown", None
