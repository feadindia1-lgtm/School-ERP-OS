# Cleanup for payments_ui_setup.py: removes ONLY the throwaway tenant with the given test-pay- slug and its tenant-scoped docs.
import os, sys
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv("/app/backend/.env")
slug = sys.argv[1]
assert slug.startswith("test-pay-ui"), "refusing to delete non-test tenant"
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
t = db.tenants.find_one({"slug": slug})
assert t, "tenant not found"
tid = t["_id"]
total = 0
for name in db.list_collection_names():
    if name == "tenants":
        continue
    r = db[name].delete_many({"tenant_id": {"$in": [tid, str(tid)]}})
    total += r.deleted_count
db.tenants.delete_one({"_id": tid})
print("deleted docs:", total, "tenant:", slug)
