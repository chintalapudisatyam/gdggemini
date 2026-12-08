"""In-memory pub/sub manager for Server-Sent Events (SSE) real-time collaboration."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import datetime, timezone

MAX_SUBSCRIBERS_PER_TRIP = 50
MAX_TOTAL_SUBSCRIBERS = 500


class SubscriberLimitError(Exception):
    """Raised when SSE subscriber capacity is exceeded."""


class TripRealtimeHub:
    """Broadcasts trip update events to all connected SSE clients for a trip."""

    def __init__(
        self,
        max_per_trip: int = MAX_SUBSCRIBERS_PER_TRIP,
        max_total: int = MAX_TOTAL_SUBSCRIBERS,
    ) -> None:
        self._subscribers: dict[int, set[asyncio.Queue[str]]] = defaultdict(set)
        self._max_per_trip = max_per_trip
        self._max_total = max_total

    @property
    def total_subscribers(self) -> int:
        return sum(len(subs) for subs in self._subscribers.values())

    def subscribe(self, trip_id: int) -> asyncio.Queue[str]:
        if len(self._subscribers[trip_id]) >= self._max_per_trip:
            raise SubscriberLimitError("Too many live connections for this trip.")
        if self.total_subscribers >= self._max_total:
            raise SubscriberLimitError("Server live connection capacity reached.")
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
