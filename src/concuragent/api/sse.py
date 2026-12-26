"""Server-sent event formatting for persisted workflow events."""

import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from itertools import islice

from concuragent.contracts.run import RunError
from concuragent.storage.workflow import WorkflowEvent, WorkflowStore


def format_sse(event: WorkflowEvent) -> str:
    if any(char in event.type for char in "\r\n\0"):
        raise RunError("invalid_event_type")
    data = json.dumps(asdict(event), ensure_ascii=False, separators=(",", ":"))
    return f"id: {event.seq}\nevent: {event.type}\ndata: {data}\n\n"


async def stream_events(
    store: WorkflowStore,
    run_id: str,
    *,
    after_seq: int = 0,
    limit: int | None = None,
) -> AsyncIterator[str]:
    """Replay the persisted tail, starting exclusively after the supplied cursor."""
    if after_seq < 0 or (limit is not None and limit < 0):
        raise RunError("invalid_event_cursor")
    rows = await store.list_events(run_id, after_seq=after_seq)
    for expected, event in enumerate(islice(rows, limit), after_seq + 1):
        if event.seq != expected:
            raise RunError("event_sequence_gap")
        yield format_sse(event)
