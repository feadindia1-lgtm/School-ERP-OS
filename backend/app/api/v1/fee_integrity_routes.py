"""Fees integrity (Prompt 8 follow-up): posting recovery sweep, legacy enrollment mapping, printable fee bill."""
import io
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.api.v1.fee_account_routes import apply_adjustment, process_batch
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import P_FEES_SETUP, P_FEES_VIEW
from app.services import fee_posting as P
from app.services import fees as F
from app.services.audit_service import log_event

router = APIRouter(prefix="/school/fees", tags=["fees"])
OPEN = ["due", "partially_paid"]


# ---------------- recovery ----------------
async def _ids(coll, q) -> list:
    return [d["_id"] for d in await coll.find(q, {"_id": 1}).to_list(20000)]


async def sweep(db, tid: str, user: dict, older_than: int, dry_run: bool) -> dict:
    """Find (and unless dry_run, finish or safely roll back) postings that were interrupted. Every step is idempotent."""
    cutoff = F.now() - timedelta(seconds=older_than)
    found, fixed, details = {}, {}, []

    def note(kind, n=1):
        found[kind] = found.get(kind, 0) + n

    def done(kind, item):
        fixed[kind] = fixed.get(kind, 0) + 1; details.append({"type": kind, **item})

    pays = await db.fee_payments.find({"tenant_id": tid, "status": {"$in": ["posting", "failing"]}, "created_at": {"$lte": cutoff}}).to_list(5000)
    note("interrupted_payments", len(pays))
    for p in pays if not dry_run else []:
        try:
            r = await P.post_payment(db, tid, p, on_conflict="advance")
            done("interrupted_payments", {"id": str(p["_id"]), "student_name": p.get("student_name"), "result": f"recorded as {r['receipt_no']}",
                                          "kept_as_advance": r.get("kept_as_advance", 0)})
        except HTTPException:
            done("interrupted_payments", {"id": str(p["_id"]), "student_name": p.get("student_name"), "result": "rolled back; nothing recorded"})
    ops = await db.fee_payments.find({"tenant_id": tid, "pending_op.at": {"$lte": cutoff}}).to_list(5000)
    note("interrupted_payment_changes", len(ops))
    for p in ops if not dry_run else []:
        kind = p["pending_op"]["kind"]
        r = await P.run_payment_op(db, tid, p, on_conflict="advance")
        done("interrupted_payment_changes", {"id": str(p["_id"]), "receipt_no": p.get("receipt_no"), "operation": kind,
                                             "result": "completed" if p["pending_op"].get("plan") and not p["pending_op"].get("aborting") else "rolled back",
                                             "status": r["status"]})
    refunds = await db.fee_refunds.find({"tenant_id": tid, "status": "processing", "processing_at": {"$lte": cutoff}}).to_list(5000)
    note("interrupted_refunds", len(refunds))
    for r in refunds if not dry_run else []:
        rid, pid = str(r["_id"]), F.oid(r["payment_id"])
        if await db.fee_payments.find_one({"_id": pid, "pending_op.key": f"ref:{rid}"}, {"_id": 1}):
            continue
        if await P.has_op(db, "fee_payments", pid, f"ref:{rid}"):
            await P.finalize_refund(db, rid, r["plan"]); done("interrupted_refunds", {"id": rid, "result": "approved"})
        else:
            await P._revert_refund(db, rid); done("interrupted_refunds", {"id": rid, "result": "returned to requested"})
    adjs = await db.fee_adjustments.find({"tenant_id": tid, "status": "approved", "created_at": {"$lte": cutoff},
                                          "$or": [{"decided_at": None}, {"decided_at": {"$lte": cutoff}}]}).to_list(5000)
    note("unapplied_adjustments", len(adjs))
    for a in adjs if not dry_run else []:
        ok = await apply_adjustment(db, tid, user, a)
        done("unapplied_adjustments", {"id": str(a["_id"]), "result": "applied" if ok else "failed: outstanding is now lower"})
    batches = await db.fee_payment_batches.find({"tenant_id": tid, "status": "processing", "created_at": {"$lte": cutoff}}).to_list(1000)
    note("interrupted_family_collections", len(batches))
    for b in batches if not dry_run else []:
        b2 = await process_batch(db, user, b)
        done("interrupted_family_collections", {"id": str(b["_id"]), "result": b2["status"], "completed": b2["completed_count"], "of": len(b2["shares"])})
    note("family_collections_needing_retry", await db.fee_payment_batches.count_documents({"tenant_id": tid, "status": {"$in": ["partial", "failed"]}}))
    for coll in ("fee_demands", "fee_payments"):
        ids = await _ids(db[coll], {"tenant_id": tid, "posting_ops": {"$elemMatch": {"posted": False, "at": {"$lte": cutoff}}}})
        note("unposted_ledger_records", len(ids))
        for _id in ids if not dry_run else []:
            n = await P.flush_ledger(db, coll, _id)
            done("unposted_ledger_records", {"id": str(_id), "collection": coll, "entries_written": n})
    mismatch = {"tenant_id": tid, "$or": [{"outstanding": {"$gt": 0}, "status": {"$nin": OPEN}}, {"outstanding": {"$lte": 0}, "status": {"$in": OPEN}},
                                          {"outstanding": {"$gt": 0}, "paid": {"$gt": 0}, "status": "due"}, {"outstanding": {"$gt": 0}, "paid": 0, "status": "partially_paid"}]}
    ids = await _ids(db.fee_demands, mismatch)
    note("demand_status_mismatch", len(ids))
    for _id in ids if not dry_run else []:
        await F.refresh_status(db, _id); done("demand_status_mismatch", {"id": str(_id)})
    return {"dry_run": dry_run, "older_than_seconds": older_than, "found": found, "fixed": fixed, "details": details[:500],
            "healthy": not any(v for k, v in found.items())}


@router.get("/recovery/status")
async def recovery_status(older_than_seconds: int = Query(120, ge=0, le=86400), user: dict = Depends(require_permission(P_FEES_SETUP))):
    return await sweep(get_db(), user["tenant_id"], user, older_than_seconds, dry_run=True)


class RecoveryIn(BaseModel):
    older_than_seconds: int = 120


@router.post("/recovery/run")
async def recovery_run(payload: RecoveryIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    if not 0 <= payload.older_than_seconds <= 86400:
        F.err(422, "invalid_window", "older_than_seconds must be between 0 and 86400")
    rep = await sweep(get_db(), user["tenant_id"], user, payload.older_than_seconds, dry_run=False)
    await log_event(action="fees.recovery.run", resource="fee_recovery", resource_id=user["tenant_id"], tenant_id=user["tenant_id"], actor=user,
                    request=request, new_value=payload.model_dump(), metadata={"found": rep["found"], "fixed": rep["fixed"]})
    return rep


# ---------------- legacy enrollment mapping ----------------
async def _year_classes(db, tid, yid) -> list[dict]:
    secs: dict[str, list] = {}
    for s in await db.academic_sections.find({"tenant_id": tid, "academic_year_id": yid}).sort("name", 1).to_list(5000):
        secs.setdefault(s["class_id"], []).append({"id": str(s["_id"]), "name": s["name"]})
    return [{"id": str(c["_id"]), "name": c["name"], "code": c.get("code"), "sections": secs.get(str(c["_id"]), [])}
            for c in await db.academic_classes.find({"tenant_id": tid, "academic_year_id": yid}).sort("name", 1).to_list(2000)]


@router.get("/enrollment-mapping")
async def enrollment_mapping(academic_year_id: str, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid = get_db(), user["tenant_id"]
    enrolls = [e for e in (await F.year_enrollments(db, tid, academic_year_id)).values() if e["match_issues"]]
    studs = {str(s["_id"]): s for s in await db.students.find({"tenant_id": tid, "_id": {"$in": [F.oid(e["student_id"]) for e in enrolls]}}).to_list(20000)}
    rows = [{"enrollment_id": str(e["_id"]), "student_id": e["student_id"], "admission_number": studs.get(e["student_id"], {}).get("admission_number"),
             "student_name": " ".join(x for x in [studs.get(e["student_id"], {}).get("first_name"), studs.get(e["student_id"], {}).get("last_name")] if x),
             "academic_year": e.get("academic_year"), "class_name": e.get("class_name"), "section": e.get("section"), "issues": e["match_issues"],
             "messages": [F.MATCH_ISSUES[i] for i in e["match_issues"]], "duplicate_enrollment_ids": e.get("duplicate_enrollment_ids", []),
             "mappable": "multiple_enrollments" not in e["match_issues"]} for e in enrolls]
    return {"rows": rows, "classes": await _year_classes(db, tid, academic_year_id),
            "note": "Students listed here are skipped by demand generation until their enrollment is mapped. Issued demands are never changed."}


class MapIn(BaseModel):
    academic_year_id: str
    class_id: str
    section_id: str | None = None


@router.post("/enrollment-mapping/{eid}")
async def map_enrollment(eid: str, payload: MapIn, request: Request, user: dict = Depends(require_permission(P_FEES_SETUP))):
    db, tid, yid = get_db(), user["tenant_id"], payload.academic_year_id
    e = await db.student_enrollments.find_one({"_id": F.oid(eid), "tenant_id": tid})
    year = await db.academic_years.find_one({"_id": F.oid(yid), "tenant_id": tid})
    if not e or not year:
        F.err(404, "not_found", "Enrollment or academic year not found")
    if e.get("academic_year_id") not in (None, yid) or (not e.get("academic_year_id") and e.get("academic_year") != year["name"]):
        F.err(422, "wrong_year", "This enrollment does not belong to the selected academic year")
    match = (await F.year_enrollments(db, tid, yid, [e["student_id"]])).get(e["student_id"]) or {}
    if "multiple_enrollments" in match.get("match_issues", []):
        F.err(409, "multiple_enrollments", "The student has more than one active enrollment this year. End the wrong one in the student record first.")
    cls = next((c for c in await _year_classes(db, tid, yid) if c["id"] == payload.class_id), None)
    if not cls:
        F.err(422, "invalid_class", "Choose a class from this academic year")
    if cls["sections"] and payload.section_id not in {s["id"] for s in cls["sections"]}:
        F.err(422, "section_required", f"Choose one of the sections of {cls['name']}")
    if not cls["sections"] and payload.section_id:
        F.err(422, "invalid_section", f"{cls['name']} has no sections")
    prev = {k: e.get(k) for k in ("class_id", "section_id", "academic_year_id")}
    new = {"class_id": cls["id"], "section_id": payload.section_id, "academic_year_id": yid}
    await db.student_enrollments.update_one({"_id": e["_id"]}, {"$set": {**new, "fee_mapping": {
        "by": user["id"], "by_name": user.get("full_name"), "at": F.now(), "previous": prev}}})
    assigned = []
    for st in await db.fee_structures.find({"tenant_id": tid, "academic_year_id": yid, "status": "active",
                                            "$or": [{"class_ids": cls["id"]}, {"class_ids": {"$in": [None, []]}}]}).to_list(200):
        sid_ = str(st["_id"])
        if not await db.fee_assignments.find_one({"tenant_id": tid, "structure_id": sid_, "class_id": cls["id"], "status": "active"}, {"_id": 1}):
            continue
        res = await db.fee_assignments.update_one({"tenant_id": tid, "student_id": e["student_id"], "structure_id": sid_}, {"$setOnInsert": {
            "tenant_id": tid, "student_id": e["student_id"], "structure_id": sid_, "enrollment_id": eid, "academic_year_id": yid,
            "class_id": cls["id"], "section_id": payload.section_id, "status": "active", "source": "enrollment_mapping",
            "created_at": F.now(), "created_by": user["id"]}}, upsert=True)
        if res.upserted_id:
            assigned.append(st["name"])
    await log_event(action="fees.enrollment.map", resource="student_enrollment", resource_id=eid, tenant_id=tid, actor=user, request=request,
                    old_value=prev, new_value=new, metadata={"student_id": e["student_id"], "class_name": e.get("class_name"), "section": e.get("section"),
                                                             "structures_assigned": assigned})
    return {"enrollment_id": eid, **new, "issues_before": match.get("match_issues", []), "structures_assigned": assigned}


# ---------------- printable fee bill ----------------
@router.get("/students/{sid}/bill.pdf")
async def fee_bill_pdf(sid: str, academic_year_id: str, up_to_date: str | None = None, open_only: bool = False,
                       user: dict = Depends(require_permission(P_FEES_VIEW))):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    db, tid = get_db(), user["tenant_id"]
    s = await db.students.find_one({"_id": F.oid(sid), "tenant_id": tid})
    year = await db.academic_years.find_one({"_id": F.oid(academic_year_id), "tenant_id": tid})
    if not s or not year:
        F.err(404, "not_found", "Student or academic year not found")
    q = {"tenant_id": tid, "student_id": sid, "academic_year_id": academic_year_id}
    if up_to_date:
        q["due_date"] = {"$lte": F.parse_date(up_to_date).isoformat()}
    if open_only:
        q["status"] = {"$in": OPEN}
    ds = await db.fee_demands.find(q).sort([("due_date", 1), ("fee_head_name", 1)]).to_list(5000)
    pays = await db.fee_payments.find({"tenant_id": tid, "student_id": sid, "academic_year_id": academic_year_id, "status": "recorded"}).to_list(2000)
    enr = (await F.year_enrollments(db, tid, academic_year_id, [sid], active_only=False)).get(sid) or {}
    tenant = await db.tenants.find_one({"_id": F.oid(tid)}) or {}
    cur = (await F.get_settings(db, tid))["currency"] or (ds[0]["currency"] if ds else None)
    today = await F.school_today(db, tid)
    m = lambda v: F.money(v, cur)
    tot = {k: sum(d.get(k, 0) for d in ds) for k in ("gross", "discount", "late_fee", "adjustment_total", "net", "paid", "outstanding")}
    overdue = sum(d["outstanding"] for d in ds if d["status"] in OPEN and d["due_date"] < today)
    next_due = min((d["due_date"] for d in ds if d["status"] in OPEN and d["due_date"] >= today), default=None)
    advance = sum(p["unallocated"] for p in pays)
    name = " ".join(x for x in [s.get("first_name"), s.get("last_name")] if x)
    ref = f"BILL-{s.get('admission_number') or sid[-6:]}-{today.replace('-', '')}"
    ss = getSampleStyleSheet(); buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=24, bottomMargin=24, title=f"Fee bill {ref}")
    small = ss["BodyText"].clone("small", fontSize=7.5, leading=9)
    story = [Paragraph(f"<b>{tenant.get('name', 'School')}</b>", ss["Title"]),
             Paragraph(f"FEE BILL \u2014 statement of dues &nbsp; <font size=9>{ref}</font>", ss["Heading3"])]
    cls = f"{enr.get('class_name') or s.get('class_name') or '-'} {enr.get('section') or s.get('section') or ''}".strip()
    info = [["Student", name, "Academic year", year["name"]], ["Admission no.", s.get("admission_number") or "-", "Class / section", cls],
            ["Issued on", today, "Currency", cur or "-"]]
    if up_to_date or open_only:
        info.append(["Showing", ("unpaid items only" if open_only else "all items") + (f", due up to {F.parse_date(up_to_date).isoformat()}" if up_to_date else ""), "", ""])
    story += [Table(info, colWidths=[80, 250, 90, 250], style=[("FONTSIZE", (0, 0), (-1, -1), 9), ("TEXTCOLOR", (0, 0), (0, -1), colors.grey),
                                                                ("TEXTCOLOR", (2, 0), (2, -1), colors.grey)]), Spacer(1, 8)]
    head = ["Fee head", "Period", "Due date", "Amount", "Discount", "Late fee", "Adjustment", "Net due", "Paid", "Balance", "Status"]
    rows = [head]
    for d in ds:
        fee = d["fee_head_name"] + "".join(f"<br/><font color='#047857'>{ln['name']}</font>" for ln in d.get("discount_lines") or [])
        rows.append([Paragraph(fee, small), d["period_label"], d["due_date"], m(d["gross"]), ("-" + m(d["discount"])) if d["discount"] else "",
                     m(d["late_fee"]) if d["late_fee"] else "", m(d.get("adjustment_total", 0)) if d.get("adjustment_total") else "",
                     m(d["net"]), m(d["paid"]), m(d["outstanding"]), d["status"].replace("_", " ")])
    rows.append(["Total", "", "", m(tot["gross"]), "-" + m(tot["discount"]) if tot["discount"] else "", m(tot["late_fee"]) if tot["late_fee"] else "",
                 m(tot["adjustment_total"]) if tot["adjustment_total"] else "", m(tot["net"]), m(tot["paid"]), m(tot["outstanding"]), ""])
    story.append(Table(rows, repeatRows=1, colWidths=[150, 80, 58, 62, 62, 52, 62, 62, 62, 62, 54], style=TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 7.5), ("ALIGN", (3, 0), (9, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")])))
    summary = [["Total due (net)", m(tot["net"])], ["Amount paid", m(tot["paid"])], ["Outstanding balance", m(tot["outstanding"])],
               ["  of which overdue", m(overdue)], ["Next due date", next_due or "-"]]
    if advance:
        summary.append(["Advance held on account", m(advance)])
    story += [Spacer(1, 10), Table(summary, colWidths=[150, 110], hAlign="RIGHT", style=[
        ("FONTSIZE", (0, 0), (-1, -1), 9), ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTNAME", (0, 2), (-1, 2), "Helvetica-Bold"),
        ("LINEABOVE", (0, 2), (-1, 2), 0.6, colors.black)])]
    if not ds:
        story.append(Paragraph("No fee demands have been issued for this period.", ss["BodyText"]))
    story += [Spacer(1, 12), Paragraph("This is a fee bill (statement of dues), not a receipt. Payments are acknowledged only by a numbered fee receipt. "
                                       "Amounts reflect issued demands, discounts, late fees and approved adjustments as of the issue date.", ss["Italic"])]
    doc.build(story)
    return StreamingResponse(io.BytesIO(buf.getvalue()), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{ref}.pdf"'})
