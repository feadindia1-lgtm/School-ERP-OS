# Payroll UI test setup: users, employees (one linked to teacher), Nov 2026 staff attendance. Usage: python payroll_ui_setup.py <slug>
import json, os, sys, requests
BASE = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
slug = sys.argv[1]
assert slug.startswith("test-prl-")
s = requests.Session()
r = s.post(f"{BASE}/api/v1/auth/login", json={"email": f"own@{slug}.example.com", "password": "SchoolOwner@123"}); assert r.status_code == 200, r.text
out = {"slug": slug, "users": {}}
for who, role in (("hr", "hr_officer"), ("prin", "principal"), ("acc", "accountant"), ("t1", "teacher")):
    r = s.post(f"{BASE}/api/v1/school/users", json={"email": f"{who}@{slug}.example.com", "full_name": f"TEST {who}", "password": "Staff@12345", "role": role})
    print(who, r.status_code); out["users"][who] = r.json().get("id")
emps = []
for first, uid in (("Asha", out["users"]["t1"]), ("Ravi", None)):
    r = s.post(f"{BASE}/api/v1/school/staff/employees", json={"first_name": f"TEST_{first}", "last_name": "Test", "joining_date": "2026-01-01", "user_id": uid})
    print("emp", r.status_code, r.text[:120]); emps.append(r.json()["id"])
out["emps"] = emps
days = [f"2026-11-{d:02d}" for d in (2, 3, 4, 5, 6, 9, 10)]
for eid in emps:
    for d in days:
        st = "absent" if d == "2026-11-03" else "present"
        r = s.post(f"{BASE}/api/v1/school/attendance/staff/manual", json={"employee_id": eid, "date": d, "status": st, "reason": "TEST seed"})
        assert r.status_code == 200, r.text
print(json.dumps(out)); json.dump(out, open("/tmp/prlui.json", "w"))
