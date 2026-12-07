"""In-memory pub/sub manager for Server-Sent Events (SSE) real-time collaboration."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import datetime, timezone


class TripRealtimeHub:
    """Broadcasts trip update events to all connected SSE clients for a trip."""

    def __init__(self) -> None:
        self._subscribers: dict[int, set[asyncio.Queue[str]]] = defaultdict(set)

    def subscribe(self, trip_id: int) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=50)
        self._subscribers[trip_id].add(queue)
        return queue

    def unsubscribe(self, trip_id: int, queue: asyncio.Queue[str]) -> None:
        subs = self._subscribers.get(trip_id)
        if subs is not None:
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(trip_id, None)

    async def publish(self, trip_id: int, event_type: str, payload: dict | None = None) -> None:
        subs = list(self._subscribers.get(trip_id, ()))
        if not subs:
            return
        message = json.dumps(
            {
                "type": event_type,
                "trip_id": trip_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "payload": payload or {},
            }
        )
        for queue in subs:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass


realtime_hub = TripRealtimeHub()
