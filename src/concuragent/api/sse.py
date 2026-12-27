"""Server-sent event formatting for persisted workflow events."""

import json
from collections.abc import AsyncIterator
from dataclasses import asdict

from concuragent.contracts.run import RunError
from concuragent.storage.workflow import WorkflowEvent, WorkflowStore


def format_sse(event: WorkflowEvent, *, named: bool = True) -> str:
    if any(char in event.type for char in "\r\n\0"):
        raise RunError("invalid_event_type")
    data = json.dumps(asdict(event), ensure_ascii=False, separators=(",", ":"))
    event_type = f"event: {event.type}\n" if named else ""
    return f"id: {event.seq}\n{event_type}data: {data}\n\n"


async def stream_events(
    store: WorkflowStore,
    run_id: str,
    *,
    after_seq: int = 0,
    limit: int | None = None,
    named: bool = True,
) -> AsyncIterator[str]:
    """Replay the persisted tail, starting exclusively after the supplied cursor."""
    if after_seq < 0 or (limit is not None and limit < 0):
        raise RunError("invalid_event_cursor")
    rows = await store.list_events(run_id, after_seq=after_seq, limit=limit)
    for expected, event in enumerate(rows, after_seq + 1):
        if event.seq != expected:
            raise RunError("event_sequence_gap")
        yield format_sse(event, named=named)
