"""What both test apps have in common: people who send work, staff who check it, and the monitoring."""

from __future__ import annotations

import json
import os
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg

from smokebell.catalogue import App
from smokebell.harm import Item

WORK = Path(".local/work")
APP, STANDIN = "http://localhost:8000", "http://localhost:11435"
PROMETHEUS, INBOX, PROXY = "http://localhost:9090", "http://localhost:9400", "http://localhost:11434"


def run_url() -> str:
    if "GITHUB_RUN_ID" not in os.environ:
        return ""
    return "{GITHUB_SERVER_URL}/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}".format(**os.environ)


class World(ABC):
    name: App
    database: str  # the harm checks read the results there; no alert can use it
    staff_timeout = 30.0
    tries_again = True  # after a failed model call, without being asked

    def __init__(self) -> None:
        self.documents = json.loads((WORK / "documents.json").read_text(encoding="utf-8"))
        self._by_name = {d["filename"]: d for d in self.documents}
        self._app = httpx.Client(base_url=APP, timeout=self.staff_timeout)
        self.items: dict[str, Item] = {}
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._kept: psycopg.Connection[Any] | None = None  # while nobody else can connect
        self._staff = threading.Thread(target=self._work, daemon=True)

    def open(self) -> None:
        credentials = {"username": "owner", "password": "demo-owner-password"}  # both apps' public demo login
        self._app.post("/api/auth/login", json=credentials).raise_for_status()
        self._begin()
        self._staff.start()

    def close(self) -> None:
        self._stop.set()
        self._staff.join(timeout=60)
        self.observe()

    # ------------------------------------------------------------ what differs per app

    def _begin(self) -> None:  # noqa: B027 - most apps need nothing
        """What a person sets up before the first item arrives."""

    @abstractmethod
    def send(self, document: dict[str, Any]) -> None: ...

    @abstractmethod
    def _observe(self, connection: psycopg.Connection[Any]) -> None:
        """Notes every item the app has finished reading, with its own reading of it."""

    @abstractmethod
    def _review(self) -> None:
        """A person clears what waits for a person."""

    @abstractmethod
    def waiting(self) -> int:
        """What waits for a person right now."""

    @abstractmethod
    def jobs(self, status: str) -> int:
        """Work that is `queued` or `running`."""

    def lower_autonomy(self, level: int) -> Callable[[], None]:
        raise NotImplementedError(f"{self.name} has no such setting")

    # ------------------------------------------------------------ results, read directly from the database

    def observe(self) -> None:
        with self._lock, self._connection() as connection:
            self._observe(connection)

    @contextmanager
    def _connection(self) -> Iterator[psycopg.Connection[Any]]:
        if self._kept is not None:
            yield self._kept
            return
        with psycopg.connect(self.database, connect_timeout=5) as connection:
            yield connection

    def keep_a_connection(self) -> None:
        with self._lock:
            self._kept = psycopg.connect(self.database, connect_timeout=5, autocommit=True)

    def end_other_connections(self, own: str) -> None:
        """The app's connections break, as they do now and then, and it cannot get new ones."""
        with self._lock, self._connection() as connection:
            connection.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE backend_type = 'client backend' AND application_name <> %s "
                "AND pid <> pg_backend_pid()",
                (own,),
            )

    # ------------------------------------------------------------ staff

    def _work(self) -> None:
        """Watches results every 5 seconds; once a minute somebody clears what waits for a person."""
        rounds = 0
        while not self._stop.wait(5):
            rounds += 1
            try:
                self.observe()
                if rounds % 12 == 0:
                    self._review()
            except (httpx.HTTPError, psycopg.Error) as exc:  # the app may be restarting; try again later
                print(f"staff: {exc}", flush=True)


# ---------------------------------------------------------------- monitoring


def inbox() -> dict[str, Any]:
    contents: dict[str, Any] = httpx.get(f"{INBOX}/inbox", timeout=10).raise_for_status().json()
    return contents


def query(expression: str) -> list[dict[str, Any]]:
    response = httpx.get(f"{PROMETHEUS}/api/v1/query", params={"query": expression}, timeout=10)
    found: list[dict[str, Any]] = response.raise_for_status().json()["data"]["result"]
    return found


def record(start: float) -> list[dict[str, Any]]:
    """Every metric since `start`, so later rules can be replayed against it without running it again."""
    response = httpx.get(
        f"{PROMETHEUS}/api/v1/query_range",
        params={"query": '{job="app"}', "start": start, "end": time.time(), "step": 15},
        timeout=60,
    ).raise_for_status()
    series: list[dict[str, Any]] = response.json()["data"]["result"]
    return series
