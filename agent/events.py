"""Шина событий агента: живой статус разбора для веб-интерфейса.

Узлы графа и цикл поллинга публикуют события; веб-слой отдаёт их браузеру,
параллельно всё пишется в logs/events.jsonl для послемортемного просмотра.
Кольцевой буфер в памяти — браузер при подключении получает последние события
и дальше догоняет инкрементально по id.
"""

import itertools
import json
import threading
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from agent.config import get_settings

_counter = itertools.count(1)


class EventBus:
    def __init__(self, maxlen: int = 500):
        self._events: deque[dict] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._log_path: Optional[Path] = None

    def bind_log(self, log_dir: str) -> None:
        path = Path(log_dir)
        path.mkdir(parents=True, exist_ok=True)
        self._log_path = path / "events.jsonl"

    def emit(self, type_: str, **payload: Any) -> dict:
        event = {"id": next(_counter), "ts": round(time.time(), 3), "type": type_,
                 **payload}
        with self._lock:
            self._events.append(event)
            if self._log_path is not None:
                with open(self._log_path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def since(self, last_id: int) -> list[dict]:
        with self._lock:
            return [e for e in self._events if e["id"] > last_id]


@lru_cache
def bus() -> EventBus:
    return EventBus()


def emit(type_: str, **payload: Any) -> None:
    """Публикация события; сбой шины не должен ронять пайплайн."""
    try:
        bus().emit(type_, **payload)
    except Exception:
        pass


def init_bus() -> EventBus:
    b = bus()
    b.bind_log(get_settings().log_dir)
    return b
