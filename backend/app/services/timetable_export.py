"""Timetable export builders: CSV (data exchange), XLSX (review/edit), PDF (print)."""
import csv
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

DAY_LABELS = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday",
              "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}
ROW_FIELDS = ["school", "academic_year", "version", "status", "section", "weekday", "period_no",
              "start_time", "end_time", "subject", "teacher", "room", "label"]


def meta_lines(meta: dict) -> list[str]:
    return [f"School: {meta['school']}", f"Academic year: {meta['academic_year']}",
            f"Version: {meta['version']}  |  Status: {meta['status'].upper()}",
            f"Generated: {meta['generated_at']}"]


def build_csv(meta: dict, rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=ROW_FIELDS)
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in ROW_FIELDS} | {"school": meta["school"], "academic_year": meta["academic_year"],
                                                            "version": meta["version"], "status": meta["status"]})
    return buf.getvalue().encode("utf-8-sig")


def build_xlsx(meta: dict, grids: list[dict], rows: list[dict]) -> bytes:
    wb = Workbook()
    info = wb.active
    info.title = "Info"
    for i, line in enumerate(meta_lines(meta), start=1):
        info.cell(row=i, column=1, value=line).font = Font(bold=i == 1, size=12 if i == 1 else 11)
    info.column_dimensions["A"].width = 70
    head_fill = PatternFill("solid", fgColor="1F2937")
    used: set[str] = set()
    for g in grids:
        name = "".join(ch for ch in g["title"] if ch not in "[]:*?/\\")[:28] or "Sheet"
        base, n = name, 1
        while name in used:
            n += 1
            name = f"{base[:25]}-{n}"
        used.add(name)
        ws = wb.create_sheet(name)
        ws.cell(row=1, column=1, value=f"{g['title']} — {meta['school']} — {meta['academic_year']} — v{meta['version']} ({meta['status']})").font = Font(bold=True)
        ws.cell(row=3, column=1, value="Period")
        for j, day in enumerate(g["days"], start=2):
            ws.cell(row=3, column=j, value=DAY_LABELS.get(day, day))
            ws.column_dimensions[ws.cell(row=3, column=j).column_letter].width = 22
        for c in ws[3]:
            c.font = Font(bold=True, color="FFFFFF"); c.fill = head_fill
        ws.column_dimensions["A"].width = 18
        for i, p in enumerate(g["periods"], start=4):
            ws.cell(row=i, column=1, value=p["header"]).alignment = Alignment(wrap_text=True, vertical="top")
            for j, day in enumerate(g["days"], start=2):
                cell = ws.cell(row=i, column=j, value=g["cells"].get((day, p["period_no"]), "Break" if p.get("is_break") else ""))
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[i].height = 48
    flat = wb.create_sheet("All lessons")
    flat.append(ROW_FIELDS)
    for c in flat[1]:
        c.font = Font(bold=True)
    for r in rows:
        flat.append([meta["school"], meta["academic_year"], meta["version"], meta["status"]] + [r.get(k, "") for k in ROW_FIELDS[4:]])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def build_pdf(meta: dict, grids: list[dict]) -> bytes:
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm,
                            title=f"Timetable — {meta['school']}")
    ss = getSampleStyleSheet()
    cell_style = ss["BodyText"].clone("cell", fontSize=7.5, leading=9)
    head_style = ss["BodyText"].clone("head", fontSize=8, leading=10, textColor=colors.white)
    story = []
    if not grids:
        story += [Paragraph(meta["school"], ss["Title"]), Paragraph("No timetable data to export.", ss["BodyText"])]
    for idx, g in enumerate(grids):
        if idx:
            story.append(PageBreak())
        status = meta["status"].upper()
        story.append(Paragraph(f"<b>{meta['school']}</b> — {g['title']}", ss["Heading2"]))
        story.append(Paragraph(f"Academic year {meta['academic_year']} &nbsp;|&nbsp; Version {meta['version']} &nbsp;|&nbsp; "
                               f"<b>{status}</b> &nbsp;|&nbsp; Generated {meta['generated_at']}", ss["BodyText"]))
        story.append(Spacer(1, 4 * mm))
        data = [[Paragraph("Period", head_style)] + [Paragraph(DAY_LABELS.get(d, d), head_style) for d in g["days"]]]
        for p in g["periods"]:
            row = [Paragraph(p["header"].replace("\n", "<br/>"), cell_style)]
            for d in g["days"]:
                txt = g["cells"].get((d, p["period_no"]), "Break" if p.get("is_break") else "")
                row.append(Paragraph(txt.replace("\n", "<br/>"), cell_style))
            data.append(row)
        avail = landscape(A4)[0] - 24 * mm
        first = 30 * mm
        widths = [first] + [(avail - first) / max(1, len(g["days"]))] * len(g["days"])
        t = Table(data, colWidths=widths, repeatRows=1)
        style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
                 ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9CA3AF")),
                 ("VALIGN", (0, 0), (-1, -1), "TOP")]
        for i, p in enumerate(g["periods"], start=1):
            if p.get("is_break"):
                style.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#F3F4F6")))
        t.setStyle(TableStyle(style))
        story.append(t)
    doc.build(story)
    return out.getvalue()
