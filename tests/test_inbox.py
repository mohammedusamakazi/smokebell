from __future__ import annotations

from fastapi.testclient import TestClient

from smokebell.inbox import Inbox, create_app


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def alert(name: str, status: str = "firing", **labels: str) -> dict:
    return {"alerts": [{"status": status, "labels": {"alertname": name, **labels}, "annotations": {}}]}


def test_an_alert_is_kept_with_the_time_it_arrived() -> None:
    inbox = Inbox(clock := Clock())
    clock.now = 1060
    inbox.receive(alert("WorkWaiting", symptom="work_stuck", severity="page"))
    [received] = inbox.contents()["received"]
    assert (received["at"], received["name"], received["symptom"]) == (1060, "WorkWaiting", "work_stuck")
    assert received["source"] == "alertmanager"


def test_the_watchdog_speaks_once_when_the_heartbeat_stops_and_once_when_it_returns() -> None:
    inbox = Inbox(clock := Clock(), silence=240)
    for _ in range(5):
        clock.now += 60
        inbox.receive(alert("Heartbeat"))
        inbox.check_heartbeat()
    assert inbox.contents()["received"] == [] and inbox.contents()["heartbeats"] == 5

    clock.now += 240
    inbox.check_heartbeat()
    assert inbox.contents()["received"] == []
    clock.now += 1
    inbox.check_heartbeat()
    inbox.check_heartbeat()
    inbox.receive(alert("Heartbeat"))
    received = inbox.contents()["received"]
    assert [(r["name"], r["status"], r["source"]) for r in received] == [
        ("HeartbeatMissing", "firing", "watchdog"),
        ("HeartbeatMissing", "resolved", "watchdog"),
    ]
    assert received[0]["symptom"] == "monitoring_broken"


def test_a_heartbeat_that_never_starts_is_noticed_too() -> None:
    inbox = Inbox(clock := Clock(), silence=240)
    clock.now += 241
    inbox.check_heartbeat()
    assert len(inbox.contents()["received"]) == 1


def test_a_resolved_heartbeat_does_not_count_as_a_sign_of_life() -> None:
    inbox = Inbox(clock := Clock(), silence=240)
    clock.now += 200
    inbox.receive(alert("Heartbeat", status="resolved"))
    clock.now += 50
    inbox.check_heartbeat()
    assert [r["name"] for r in inbox.contents()["received"]] == ["HeartbeatMissing"]


def test_the_web_app_runs_the_watchdog() -> None:
    import time

    with TestClient(create_app(Inbox(silence=0.1))) as client:
        assert client.post("/alerts", json=alert("ModelErrors")).status_code == 200
        time.sleep(1.5)
        assert [r["name"] for r in client.get("/inbox").json()["received"]] == [
            "ModelErrors",
            "HeartbeatMissing",
        ]
