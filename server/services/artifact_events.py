"""Artifact event queue utilities used to expose workflow-produced files."""

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Iterable, Optional


@dataclass
class ArtifactEvent:
    """Represents a single file artifact surfaced to the frontend."""

    node_id: str
    attachment_id: str
    file_name: str
    relative_path: str
    workspace_path: str
    mime_type: Optional[str]
    size: Optional[int]
    sha256: Optional[str]
    data_uri: Optional[str]
    created_at: float = field(default_factory=lambda: time.time())
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    sequence: int = 0
    change_type: str = "created"
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "sequence": self.sequence,
            "node_id": self.node_id,
            "attachment_id": self.attachment_id,
            "file_name": self.file_name,
            "relative_path": self.relative_path,
            "workspace_path": self.workspace_path,
            "mime_type": self.mime_type,
            "size": self.size,
            "sha256": self.sha256,
            "data_uri": self.data_uri,
            "created_at": self.created_at,
            "change_type": self.change_type,
            "extra": self.extra,
        }


class ArtifactEventQueue:
    """Thread-safe bounded queue for artifact events."""

    def __init__(self, *, max_events: int = 2000) -> None:
        self._events: Deque[ArtifactEvent] = deque()
        self._condition = threading.Condition()
        self._max_events = max_events
        self._last_sequence = 0

    def append_many(self, events: Iterable[ArtifactEvent]) -> None:
        materialized = [event for event in events if event is not None]
        if not materialized:
            return
        with self._condition:
            for event in materialized:
                self._last_sequence += 1
                event.sequence = self._last_sequence
                self._events.append(event)
            while len(self._events) > self._max_events:
                self._events.popleft()
            self._condition.notify_all()
