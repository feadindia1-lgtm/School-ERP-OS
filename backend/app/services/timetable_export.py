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
            f"Generated: {meta['generated_at']}"] + ([meta["half_day_note"]] if meta.get("half_day_note") else [])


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
    closed_fill = PatternFill("solid", fgColor="D1D5DB")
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
            ws.cell(row=3, column=j, value=g.get("day_titles", {}).get(day) or DAY_LABELS.get(day, day))
            ws.column_dimensions[ws.cell(row=3, column=j).column_letter].width = 22
        for c in ws[3]:
            c.font = Font(bold=True, color="FFFFFF"); c.fill = head_fill
        ws.column_dimensions["A"].width = 18
        for i, p in enumerate(g["periods"], start=4):
            ws.cell(row=i, column=1, value=p["header"]).alignment = Alignment(wrap_text=True, vertical="top")
            for j, day in enumerate(g["days"], start=2):
                cell = ws.cell(row=i, column=j, value=g["cells"].get((day, p["period_no"]), "Break" if p.get("is_break") else ""))
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if (day, p["period_no"]) in g.get("closed", set()):
                    cell.fill = closed_fill; cell.font = Font(italic=True, color="374151")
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


def build_day_pdf(meta: dict, days: list[str], periods: list[dict], sections: list[dict], cells: dict,
                  colours: dict, legend: list[dict], per_page: int = 7, cutoffs: dict | None = None,
                  half_missing: list[str] | None = None) -> bytes:
    """Day-wise matrix: periods down, sections across, cells tinted by teacher colour."""
    from reportlab.lib.pagesizes import A3
    cutoffs, half_missing = cutoffs or {}, half_missing or []
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A3), leftMargin=10 * mm, rightMargin=10 * mm,
                            topMargin=10 * mm, bottomMargin=10 * mm, title=f"Day-wise timetable — {meta['school']}")
    ss = getSampleStyleSheet()
    cell_style = ss["BodyText"].clone("dcell", fontSize=7.5, leading=9)
    head_style = ss["BodyText"].clone("dhead", fontSize=8, leading=10, textColor=colors.white)
    story, first = [], True
    for day in days:
        for start in range(0, max(1, len(sections)), per_page):
            chunk = sections[start:start + per_page]
            if not first:
                story.append(PageBreak())
            first = False
            part = f" (sections {start + 1}–{start + len(chunk)} of {len(sections)})" if len(sections) > per_page else ""
            short = (f" — HALF DAY (lessons end after {next((p['header'].split(chr(10))[0] for p in periods if p['period_no'] == cutoffs[day]), 'P' + str(cutoffs[day]))})" if day in cutoffs
                     else " — HALF DAY (cutoff not configured)" if day in half_missing else "")
            story.append(Paragraph(f"<b>{meta['school']}</b> — {DAY_LABELS.get(day, day)}{short}{part}", ss["Heading2"]))
            story.append(Paragraph(f"Academic year {meta['academic_year']} | {meta['version']} | <b>{meta['status'].upper()}</b> | Generated {meta['generated_at']}", ss["BodyText"]))
            story.append(Spacer(1, 3 * mm))
            data = [[Paragraph("Period", head_style)] + [Paragraph(s["name"], head_style) for s in chunk]]
            style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
                     ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9CA3AF")), ("VALIGN", (0, 0), (-1, -1), "TOP")]
            for ri, p in enumerate(periods, start=1):
                row = [Paragraph(p["header"].replace("\n", "<br/>"), cell_style)]
                for ci, s in enumerate(chunk, start=1):
                    sp = s["periods"].get(p["period_no"])
                    c = cells.get((s["id"], day, p["period_no"]))
                    if sp is None:
                        txt = "—"
                    elif sp.get("is_break"):
                        txt = "Break"; style.append(("BACKGROUND", (ci, ri), (ci, ri), colors.HexColor("#E5E7EB")))
                    elif day in cutoffs and p["period_no"] > cutoffs[day]:
                        txt = ("!! AFTER HALF-DAY CUTOFF<br/>" + c["text"]) if c else "Closed (half day)"
                        style.append(("BACKGROUND", (ci, ri), (ci, ri), colors.HexColor("#FCA5A5" if c else "#D1D5DB")))
                    elif c:
                        txt = c["text"]
                        if colours.get(c["teacher_user_id"]):
                            style.append(("BACKGROUND", (ci, ri), (ci, ri), colors.HexColor("#" + colours[c["teacher_user_id"]])))
                    else:
                        unassigned = (s["id"], day, p["period_no"]) in cells.get("_un", set())
                        txt = "UNASSIGNED" if unassigned else "Free"
                        if unassigned:
                            style.append(("BACKGROUND", (ci, ri), (ci, ri), colors.HexColor("#FCD34D")))
                    row.append(Paragraph(txt.replace("\n", "<br/>"), cell_style))
                data.append(row)
            avail = landscape(A3)[0] - 20 * mm
            widths = [24 * mm] + [(avail - 24 * mm) / max(1, len(chunk))] * len(chunk)
            t = Table(data, colWidths=widths, repeatRows=1)
            t.setStyle(TableStyle(style))
            story.append(t)
    if legend:
        story.append(PageBreak())
        story.append(Paragraph("Teacher colours", ss["Heading2"]))
        lt = Table([[l["name"], ""] for l in legend], colWidths=[80 * mm, 20 * mm])
        lt.setStyle(TableStyle([("BACKGROUND", (1, i), (1, i), colors.HexColor("#" + l["colour"])) for i, l in enumerate(legend)]
                               + [("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#9CA3AF"))]))
        story.append(lt)
    doc.build(story)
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
        if meta.get("half_day_note"):
            story.append(Paragraph(f"<b>{meta['half_day_note']}</b>", ss["BodyText"]))
        story.append(Spacer(1, 4 * mm))
        data = [[Paragraph("Period", head_style)] + [Paragraph(g.get("day_titles", {}).get(d) or DAY_LABELS.get(d, d), head_style) for d in g["days"]]]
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
            for j, d in enumerate(g["days"], start=1):
                if (d, p["period_no"]) in g.get("closed", set()):
                    style.append(("BACKGROUND", (j, i), (j, i), colors.HexColor("#D1D5DB")))
        t.setStyle(TableStyle(style))
        story.append(t)
    doc.build(story)
    return out.getvalue()
