from __future__ import annotations

import json
import sys
import threading
from typing import Any


class EventSink:
    """Newline-delimited JSON events written to the Rust shell over stdout."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._broken = False
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")  # type: ignore[attr-defined]
        except Exception:
            pass

    def emit(self, payload: dict[str, Any]) -> None:
        if self._broken:
            return
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except (BrokenPipeError, OSError, ValueError):
                self._broken = True

    def event(self, name: str, **data: Any) -> None:
        payload = {"event": name}
        payload.update(data)
        self.emit(payload)

    def log(self, source: str, line: str, level: str = "info") -> None:
        self.emit({"event": "log", "source": source, "line": line, "level": level})

    def toast(self, message: str, level: str = "info", title: str = "") -> None:
        self.emit({"event": "toast", "message": message, "level": level, "title": title})

    def progress(
        self,
        task_id: str,
        phase: str,
        message: str = "",
        done: int = 0,
        total: int = 0,
        bytes_done: int = 0,
        bytes_total: int = 0,
        speed: float = 0.0,
        unit: str = "",
    ) -> None:
        self.emit(
            {
                "event": "progress",
                "task_id": task_id,
                "phase": phase,
                "message": message,
                "done": int(done),
                "total": int(total),
                "bytes": int(bytes_done),
                "totalBytes": int(bytes_total),
                "speed": float(speed),
                "unit": unit,
            }
        )

    def state(self, **data: Any) -> None:
        payload = {"event": "state"}
        payload.update(data)
        self.emit(payload)
