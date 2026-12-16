from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class AgentEvent:
    event_type: str
    source: str
    payload: dict[str, Any] = field(default_factory=dict)


class EventBus:
    def __init__(self):
        self._subscribers: dict[str, list[Callable]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: Callable) -> None:
        self._subscribers[event_type].append(handler)

    def publish(self, event: AgentEvent) -> None:
        for handler in self._subscribers[event.event_type]:
            handler(event)
