from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import SystemEvent
from app.api.schemas import EventRead
from app.api.utils import api_timestamp, parse_event_payload

router = APIRouter(prefix="/api/events", tags=["События"])


@router.get("", response_model=list[EventRead], summary="Журнал системных событий")
def list_events(
    limit: int = Query(default=100, ge=1, le=500),
    event_type: str | None = Query(default=None),
    object_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(SystemEvent)
    if event_type:
        query = query.filter(SystemEvent.event_type == event_type)
    if object_id:
        query = query.filter(SystemEvent.object_id == object_id)
    events = query.order_by(SystemEvent.created_at.desc(), SystemEvent.id.desc()).limit(limit).all()
    return [EventRead(
        id=event.id,
        event_type=event.event_type,
        object_id=event.object_id,
        created_at=api_timestamp(event.created_at),
        payload=parse_event_payload(event.payload),
    ) for event in events]
