"""Which claims have a gate run in flight right now.

A run is a synchronous POST the wizard awaits; when the reviewer refreshes
the page the browser drops the request but the server thread keeps going
and saves the result at the end. Nothing told the reloaded page that — it
showed the step's form as if nothing were happening. This registry is the
one place that knows: the wizard asks it on load, shows the step as running,
polls until the run lands, and refuses to start a second run on the same
claim meanwhile.

In-process only: a server restart forgets in-flight runs (their threads
died with it), which is exactly what the reloaded page should see.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class ActiveRun:
    claim_id: str
    gates: list[str]
    step: int
    started_at: float = field(default_factory=time.time)


@dataclass
class Outcome:
    error: str | None
    finished_at: float


_lock = threading.Lock()
_active: dict[str, ActiveRun] = {}
# The last run's outcome, kept briefly so a page that reloaded during a
# run that then FAILED learns why instead of finding no result at all.
_outcomes: dict[str, Outcome] = {}
_OUTCOME_TTL = 300.0


def start(claim_id: str, gates: list[str], step: int) -> bool:
    """Register a run; False when one is already in flight for the claim."""
    with _lock:
        if claim_id in _active:
            return False
        _active[claim_id] = ActiveRun(claim_id, sorted(gates), step)
        _outcomes.pop(claim_id, None)
        return True


def finish(claim_id: str, error: str | None = None) -> None:
    with _lock:
        _active.pop(claim_id, None)
        _outcomes[claim_id] = Outcome(error, time.time())


def status(claim_id: str) -> dict:
    """{running, step, gates, started_at, elapsed_s, error} — `error` is
    the last run's failure while it is recent, else None."""
    with _lock:
        run = _active.get(claim_id)
        if run is not None:
            return {
                "running": True,
                "step": run.step,
                "gates": list(run.gates),
                "started_at": run.started_at,
                "elapsed_s": max(0.0, time.time() - run.started_at),
                "error": None,
            }
        out = _outcomes.get(claim_id)
        if out is not None and time.time() - out.finished_at > _OUTCOME_TTL:
            _outcomes.pop(claim_id, None)
            out = None
        return {"running": False, "step": None, "gates": [], "started_at": None, "elapsed_s": 0.0, "error": out.error if out else None}


def reset() -> None:
    """Tests only."""
    with _lock:
        _active.clear()
        _outcomes.clear()
