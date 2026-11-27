"""Helper (not a test): craft review workbooks against the preview TEST school (own-e21e69) for UI testing.
usage: python tools_review_wb.py state | free | refill | stale-old"""
import io
import json
import os
import sys

import requests
from dotenv import dotenv_values
from openpyxl import load_workbook

BASE = dotenv_values("/app/frontend/.env")["REACT_APP_BACKEND_URL"].rstrip("/") + "/api/v1"
s = requests.Session()
r = s.post(f"{BASE}/auth/login", json={"email": "own-e21e69@wga.example.com", "password": "SchoolOwner@123"})
assert r.status_code == 200, r.text
years = s.get(f"{BASE}/school/academic/years").json()
years = years.get("items", years) if isinstance(years, dict) else years
Y = next(y for y in years if y["name"] == "WGe21e69")["id"]


def export(source="draft"):
    r = s.get(f"{BASE}/school/timetable/review-workbook", params={"academic_year_id": Y, "source": source}); assert r.status_code == 200, r.text
    wb = load_workbook(io.BytesIO(r.content))
    meta = {x[0]: x[1] for x in wb["_meta"].iter_rows(values_only=True)}
    return r.content, wb, json.loads(meta["section_cols"]), {int(k): v for k, v in json.loads(meta["period_rows"]).items()}


cmd = sys.argv[1]
if cmd == "state":
    print("year", Y)
    print("versions", [(v["version_no"], v["is_current"]) for v in s.get(f"{BASE}/school/timetable/versions", params={"academic_year_id": Y}).json()])
    print("imports", [(i["id"], i["status"], i["summary"]["total"], i["validation"]["ok"]) for i in s.get(f"{BASE}/school/timetable/review-workbook/imports", params={"academic_year_id": Y}).json()])
    v = s.post(f"{BASE}/school/timetable/school/validate", json={"academic_year_id": Y}).json()
    print("validate ok", v["ok"], v["error_count"])
    raw, wb, cols, rows = export()
    print("sheets", wb.sheetnames, [wb[n].sheet_state for n in wb.sheetnames])
    ws = wb[wb.sheetnames[2 + 3]] if len(wb.sheetnames) > 5 else None
    for n in wb.sheetnames:
        w = wb[n]
        if n in ("Monday",):
            print("freeze", w.freeze_panes, "dv", len(w.data_validations.dataValidation), "cf", len(w.conditional_formatting), "hdr", w.cell(row=2, column=1).value)
            print("row4", [w.cell(row=4, column=c).value for c in range(1, 6)])
            for p, rr in sorted(rows.items()):
                print(p, [w.cell(row=rr, column=c).value for c in range(1, 5)])
    print("Lessons filter", wb["Lessons"].auto_filter.ref)
elif cmd == "free":
    raw, wb, cols, rows = export()
    sid = sorted(cols, key=lambda k: cols[k])[0]
    ws = wb["Monday"]
    for p, rr in sorted(rows.items()):
        v = ws.cell(row=rr, column=cols[sid]).value
        if v and "[L" in str(v):
            ws.cell(row=rr, column=cols[sid]).value = "FREE"
            json.dump({"sid": sid, "row": rr, "orig": v}, open("/tmp/wb_free.json", "w"))
            print("freed", p, v); break
    wb.save("/tmp/wb_free.xlsx")
elif cmd == "refill":
    info = json.load(open("/tmp/wb_free.json"))
    raw, wb, cols, rows = export()
    ws = wb["Monday"]
    assert ws.cell(row=info["row"], column=cols[info["sid"]]).value == "FREE"
    ws.cell(row=info["row"], column=cols[info["sid"]]).value = info["orig"].split("[")[0] + "[" + [
        c[0] for c in wb["_codes"].iter_rows(min_row=2, values_only=True)
        if c[1] == info["sid"] and (info["orig"].split(" · ")[0]) and True][0] + "]" if False else info["orig"]
    # codes are regenerated per export: map original label text (without code) to the new code
    base = info["orig"].rsplit("[", 1)[0].strip()
    idx = [c.value for c in wb["_options"][1]].index(info["sid"])
    labels = [r[idx] for r in wb["_options"].iter_rows(min_row=2, values_only=True) if r[idx]]
    match = [l for l in labels if l.rsplit("[", 1)[0].strip() == base]
    ws.cell(row=info["row"], column=cols[info["sid"]]).value = match[0]
    print("refill with", match[0])
    wb.save("/tmp/wb_refill.xlsx")
elif cmd == "stale-old":
    raw, wb, cols, rows = export()
    open("/tmp/wb_stale.xlsx", "wb").write(raw)
    print("saved fresh unchanged workbook /tmp/wb_stale.xlsx")
elif cmd == "swap":
    raw, wb, cols, rows = export()
    open("/tmp/wb_stale.xlsx", "wb").write(raw)
    sid = sorted(cols, key=lambda k: cols[k])[0]
    ws = wb["Monday"]
    a, b = ws.cell(row=rows[1], column=cols[sid]).value, ws.cell(row=rows[5], column=cols[sid]).value
    ws.cell(row=rows[1], column=cols[sid]).value, ws.cell(row=rows[5], column=cols[sid]).value = b, a
    out = io.BytesIO(); wb.save(out)
    up = s.post(f"{BASE}/school/timetable/review-workbook/upload", params={"academic_year_id": Y},
                files={"file": ("TEST_swap.xlsx", out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}).json()
    print("upload", up["summary"], up["validation"]["ok"], up["partial"], [e["message"] for e in up["validation"]["errors"]])
    ap = s.post(f"{BASE}/school/timetable/review-workbook/imports/{up['id']}/apply", json={"confirm": True})
    print("apply", ap.status_code)
    pv = s.get(f"{BASE}/school/timetable/versions", params={"academic_year_id": Y}).json()[0]
    print("published still", pv["version_no"])
elif cmd == "publish":
    r = s.post(f"{BASE}/school/timetable/school/publish", json={"academic_year_id": Y, "notes": "TEST_ swap"})
    print(r.status_code, r.json().get("notifications"))
    ev = s.get(f"{BASE}/school/outbox-events", params={"event_type": "timetable.published.notice"}).json()
    print("outbox latest", [(e["recipients"], e["delivery"], e["status"]) for e in ev[:4]])
