"""Outbox: auditable, idempotent event hooks for a later communications module. No delivery here."""
from app.core.db import get_db
from app.models.timetable import OutboxEvent


async def emit_event(*, tenant_id: str, event_type: str, dedupe_key: str,
                     recipients: list[str] | None = None, payload: dict | None = None,
                     channels: list[str] | None = None, delivery: dict | None = None) -> bool:
    doc = OutboxEvent(tenant_id=tenant_id, event_type=event_type, dedupe_key=dedupe_key,
                      recipients=recipients or [], payload=payload or {},
                      channels=channels or [], delivery=delivery or {}).to_mongo()
    res = await get_db().outbox_events.update_one(
        {"tenant_id": tenant_id, "dedupe_key": dedupe_key}, {"$setOnInsert": doc}, upsert=True)
    return res.upserted_id is not None
