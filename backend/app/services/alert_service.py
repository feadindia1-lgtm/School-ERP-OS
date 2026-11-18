"""Alert service — writes system/tenant alerts."""
from app.core.db import get_db
from app.models.alert import Alert


async def create_alert(
    *,
    title: str,
    message: str,
    level: str = "info",
    tenant_id: str | None = None,
    resource: str | None = None,
    resource_id: str | None = None,
    user_id: str | None = None,
    dedupe_key: str | None = None,
) -> str | None:
    """Insert an alert. With dedupe_key, repeat calls are no-ops (returns None)."""
    doc = Alert(
        tenant_id=tenant_id,
        level=level,
        title=title,
        message=message,
        resource=resource,
        resource_id=resource_id,
        user_id=user_id,
        dedupe_key=dedupe_key,
    ).to_mongo()
    db = get_db()
    if dedupe_key:
        res = await db.alerts.update_one({"dedupe_key": dedupe_key}, {"$setOnInsert": doc}, upsert=True)
        return str(res.upserted_id) if res.upserted_id else None
    res = await db.alerts.insert_one(doc)
    return str(res.inserted_id)
