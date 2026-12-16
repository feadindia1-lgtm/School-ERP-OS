# UI-test helper for Prompt 9 (payments): seeds an already-registered throwaway school (via public URL).
# Usage: REACT_APP_BACKEND_URL=... python3 payments_ui_setup.py <slug> <owner_password>
import json, os, sys
import requests

BASE = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
slug, pw = sys.argv[1], sys.argv[2]
F = f"{BASE}/api/v1/school/fees"


def login(email, password):
    s = requests.Session()
    r = s.post(f"{BASE}/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return s


o = login(f"own@{slug}.example.com", pw)
y = o.post(f"{BASE}/api/v1/school/academic/years", json={"name": "2026-27", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_current": True}).json()["id"]
cid = o.post(f"{BASE}/api/v1/school/academic/classes", json={"academic_year_id": y, "name": "Class 1", "code": "1"}).json()["id"]
o.post(f"{BASE}/api/v1/school/academic/sections", json={"academic_year_id": y, "class_id": cid, "name": "A"})
acc_email = f"acc@{slug}.example.com"
r = o.post(f"{BASE}/api/v1/school/users", json={"email": acc_email, "full_name": "TEST Accountant", "password": "Staff@12345", "role": "accountant"})
print("accountant", r.status_code)
s = o.post(f"{BASE}/api/v1/school/students", json={"first_name": "TEST_Kid", "last_name": "Pay", "date_of_birth": "2018-01-01", "force": True}).json()
print("enrol", o.post(f"{BASE}/api/v1/school/students/{s['id']}/enrollments", json={"academic_year": "2026-27", "class_name": "Class 1", "section": "A"}).status_code)
a = login(acc_email, "Staff@12345")
print("settings", a.put(f"{F}/settings", json={"currency": "INR", "approval_threshold": 50000, "approver_roles": ["principal", "school_owner"]}).status_code)
head = a.post(f"{F}/heads", json={"name": "Tuition", "code": "TUI", "category": "tuition", "frequency": "monthly", "due_day": 10}).json()["id"]
st = a.post(f"{F}/structures", json={"academic_year_id": y, "name": "C1", "class_ids": [cid], "items": [{"fee_head_id": head, "amount": 100000}]}).json()["id"]
print("assign", a.post(f"{F}/structures/{st}/assign", json={"class_ids": [cid]}).json())
pv = a.post(f"{F}/demands/generate", json={"academic_year_id": y, "up_to_date": "2026-06-30", "dry_run": True}).json()
print("gen", a.post(f"{F}/demands/generate", json={"academic_year_id": y, "up_to_date": "2026-06-30", "preview_token": pv.get("preview_token")}).json().get("created"))
json.dump({"slug": slug, "year": y, "student": s["id"], "acc": acc_email}, open("/tmp/payui.json", "w"))
print(json.load(open("/tmp/payui.json")))
