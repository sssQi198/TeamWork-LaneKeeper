"""The only function later milestones should call to push a group event.

``publish`` accepts every event name from plan section 5.3. M2 emits
``message.created`` only. Do not call this with a placeholder payload for an
event the current milestone does not actually produce.

Typical use, after the group write has committed, from a request thread::

    from harness.realtime import publish

    publish(request.app.state.hub, group_id, "task.updated", task_payload)

``group_id`` is the id loaded from ``common.db``, never a raw path segment.
The call returns as soon as the event is scheduled. It does not open SQLite
and does not wait for WebSocket clients.
"""

import json
from typing import Any

from harness.realtime.hub import EventHub

EVENT_NAMES = frozenset(
    {
        "message.created",
        "task.created",
        "task.updated",
        "task.deleted",
        "file.uploaded",
        "file.deleted",
        "report.created",
        "assistant.status",
        "member.joined",
    }
)


def publish(hub: EventHub, group_id: str, event_name: str, data: Any) -> None:
    """Queue ``{"type": event_name, "data": data}`` for one group's sockets."""
    if event_name not in EVENT_NAMES:
        raise ValueError(f"unknown event name: {event_name}")
    if not isinstance(group_id, str) or not group_id:
        raise ValueError("group_id is required")
    try:
        encoded = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("event data must be JSON serializable") from exc
    payload = {"type": event_name, "data": json.loads(encoded)}
    hub.deliver(group_id, payload)
