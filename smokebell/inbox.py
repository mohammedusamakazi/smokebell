"""The alert inbox: what a person would have received, and when.

It is also the watchdog (docs/adr/0004). Prometheus sends a heartbeat alert all the time; if that stops, no
alert can be trusted to arrive, so the inbox raises the alarm itself.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any

from fastapi import FastAPI

HEARTBEAT = "Heartbeat"
SILENCE_SECONDS = 240.0  # a heartbeat arrives about once a minute


@dataclass(frozen=True)
class Received:
    at: float  # Unix time
    name: str
    symptom: str
    severity: str
    status: str  # firing | resolved
    summary: str
    source: str  # alertmanager | watchdog


class Inbox:
    def __init__(self, clock: Callable[[], float] = time.time, silence: float = SILENCE_SECONDS) -> None:
        self._clock = clock
        self._silence = silence
        self._lock = threading.Lock()
        self._received: list[Received] = []
        self._last_heartbeat = clock()  # allows one full period before the first heartbeat is missed
        self.heartbeats = 0
        self._alarmed = False

    def receive(self, payload: dict[str, Any]) -> None:
        with self._lock:
            for alert in payload.get("alerts", []):
                labels = alert.get("labels", {})
                status = str(alert.get("status", "firing"))
                if labels.get("alertname") == HEARTBEAT:
                    if status == "firing":
                        self._heartbeat()
                    continue
                self._add(
                    name=str(labels.get("alertname", "")),
                    symptom=str(labels.get("symptom", "")),
                    severity=str(labels.get("severity", "")),
                    status=status,
                    summary=str(alert.get("annotations", {}).get("summary", "")),
                    source="alertmanager",
                )

    def check_heartbeat(self) -> None:
        with self._lock:
            if not self._alarmed and self._clock() - self._last_heartbeat > self._silence:
                self._alarmed = True
                self._watchdog("firing")

    def _heartbeat(self) -> None:
        self._last_heartbeat = self._clock()
        self.heartbeats += 1
        if self._alarmed:
            self._alarmed = False
            self._watchdog("resolved")

    def _watchdog(self, status: str) -> None:
        self._add(
            name="HeartbeatMissing",
            symptom="monitoring_broken",
            severity="page",
            status=status,
            summary="Alerts have stopped arriving, so silence no longer means healthy",
            source="watchdog",
        )

    def _add(self, **fields: str) -> None:
        self._received.append(Received(at=self._clock(), **fields))

    def contents(self) -> dict[str, Any]:
        with self._lock:
            return {
                "heartbeats": self.heartbeats,
                "seconds_since_heartbeat": self._clock() - self._last_heartbeat,
                "received": [asdict(r) for r in self._received],
            }


def create_app(inbox: Inbox) -> FastAPI:
    @asynccontextmanager
    async def watch(_: FastAPI) -> AsyncIterator[None]:
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(1):
                inbox.check_heartbeat()

        threading.Thread(target=loop, daemon=True).start()
        yield
        stop.set()

    app = FastAPI(title="SmokeBell alert inbox", lifespan=watch)

    @app.post("/alerts")
    def alerts(payload: dict[str, Any]) -> dict[str, bool]:
        inbox.receive(payload)
        return {"ok": True}

    @app.get("/inbox")
    def contents() -> dict[str, Any]:
        return inbox.contents()

    return app


def main() -> None:
    import uvicorn

    silence = float(os.environ.get("SMOKEBELL_SILENCE_SECONDS", SILENCE_SECONDS))
    uvicorn.run(create_app(Inbox(silence=silence)), host="0.0.0.0", port=9400, log_level="warning")  # noqa: S104


if __name__ == "__main__":
    main()
