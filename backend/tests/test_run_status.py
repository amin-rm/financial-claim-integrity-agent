"""A gate run in flight is visible to a page that reloads during it: the
status endpoint names the step, a second run is refused meanwhile, the
step is recorded when the run lands, and a failure is reported once."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import active_runs, pipeline


@pytest.fixture(autouse=True)
def _clean_registry():
    active_runs.reset()
    yield
    active_runs.reset()


def _claim(client: TestClient) -> str:
    return client.post("/api/submissions", data={"invoice_no": "INV-1"}).json()["id"]


def test_status_is_idle_for_a_claim_with_no_run():
    client = TestClient(app)
    cid = _claim(client)
    s = client.get(f"/api/claims/{cid}/run/status").json()
    assert s == {"running": False, "step": None, "gates": [], "started_at": None, "elapsed_s": 0.0, "error": None}
    assert client.get("/api/claims/NOPE/run/status").status_code == 404


def test_run_in_flight_is_reported_locked_and_recorded(monkeypatch):
    client = TestClient(app)
    cid = _claim(client)
    release = threading.Event()
    real = pipeline.run_claim

    def slow(claim, gate_ids=None):
        release.wait(5)
        return real(claim, gate_ids)

    monkeypatch.setattr(pipeline, "run_claim", slow)
    done: dict = {}
    t = threading.Thread(target=lambda: done.setdefault("res", client.post(f"/api/claims/{cid}/run?gates=intake,boq_match")))
    t.start()
    for _ in range(50):
        if client.get(f"/api/claims/{cid}/run/status").json()["running"]:
            break
        time.sleep(0.05)
    s = client.get(f"/api/claims/{cid}/run/status").json()
    assert s["running"] and s["step"] == 2 and s["gates"] == ["boq_match", "intake"] and s["elapsed_s"] >= 0
    # a second run on the same claim is refused while the first is in flight
    assert client.post(f"/api/claims/{cid}/run?gates=intake").status_code == 409
    release.set()
    t.join(10)
    assert done["res"].status_code == 200
    s = client.get(f"/api/claims/{cid}/run/status").json()
    assert not s["running"] and s["error"] is None
    # the server recorded the step the run belongs to (the page that reloaded never will)
    assert client.get(f"/api/claims/{cid}").json()["review_step"] == 2
    # never backwards: a later re-run of step 1 leaves the claim at step 2
    assert client.post(f"/api/claims/{cid}/run?gates=intake").status_code == 200
    assert client.get(f"/api/claims/{cid}").json()["review_step"] == 2


def test_failed_run_reports_its_error_once(monkeypatch):
    client = TestClient(app)
    cid = _claim(client)

    def broken(claim, gate_ids=None):
        raise RuntimeError("reader down")

    monkeypatch.setattr(pipeline, "run_claim", broken)
    assert client.post(f"/api/claims/{cid}/run?gates=intake").status_code == 502
    s = client.get(f"/api/claims/{cid}/run/status").json()
    assert not s["running"] and "reader down" in s["error"]
    # the next run clears it
    monkeypatch.setattr(pipeline, "run_claim", lambda claim, gate_ids=None: pipeline.latest_run(cid) or _ok(claim))
    active_runs.start(cid, ["intake"], 1)
    assert client.get(f"/api/claims/{cid}/run/status").json()["error"] is None


def _ok(claim):
    from app.domain.models import RunResult

    return RunResult(claim_id=claim.id)
