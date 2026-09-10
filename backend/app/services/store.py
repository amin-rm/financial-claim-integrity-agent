"""SQLite persistence for submissions, run results, and review progress.

stdlib sqlite3 on purpose — no new runtime deps. Entities are stored as the
pydantic model's JSON (the Claim/RunResult schema is still evolving with the
demo and a document store survives that); real columns exist only where the
app queries by them (verdict, step). WAL + a process-wide write lock is
plenty for a single-instance demo server.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path

from app.domain.models import Claim, RunResult

DB_PATH = Path(__file__).resolve().parents[2] / "data" / "claims.db"

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
  id TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS runs (
  claim_id TEXT PRIMARY KEY,
  verdict TEXT NOT NULL,
  data TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS progress (
  claim_id TEXT PRIMARY KEY,
  step INTEGER NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS file_reads (
  claim_id TEXT NOT NULL,
  file_key TEXT NOT NULL,
  data TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (claim_id, file_key)
);
CREATE TABLE IF NOT EXISTS prefill_reads (
  file_key TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        # FastAPI serves sync endpoints from a threadpool -> share one
        # connection across threads, serialized by _lock.
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        _conn = conn
    return _conn


# ------------------------------------------------------------- submissions
def save_submission(claim: Claim) -> None:
    with _lock:
        _db().execute(
            "INSERT INTO submissions(id, data) VALUES(?, ?) "
            "ON CONFLICT(id) DO UPDATE SET data = excluded.data",
            (claim.id, claim.model_dump_json()),
        )
        _db().commit()


def get_submission(claim_id: str) -> Claim | None:
    row = _db().execute("SELECT data FROM submissions WHERE id = ?", (claim_id,)).fetchone()
    return Claim.model_validate_json(row[0]) if row else None


def list_submissions() -> list[Claim]:
    rows = _db().execute("SELECT data FROM submissions ORDER BY created_at, id").fetchall()
    return [Claim.model_validate_json(r[0]) for r in rows]


def next_claim_id() -> str:
    """Submitted claims live in their own VRM-9xxxxx range; numbering continues
    across restarts now that rows persist."""
    with _lock:
        rows = _db().execute("SELECT id FROM submissions WHERE id LIKE 'VRM-9%'").fetchall()
        top = 900000
        for (cid,) in rows:
            m = re.fullmatch(r"VRM-(9\d{5})", cid)
            if m:
                top = max(top, int(m.group(1)))
        return f"VRM-{top + 1}"


# -------------------------------------------------------------------- runs
def save_run(result: RunResult) -> None:
    with _lock:
        _db().execute(
            "INSERT INTO runs(claim_id, verdict, data) VALUES(?, ?, ?) "
            "ON CONFLICT(claim_id) DO UPDATE SET verdict = excluded.verdict, "
            "data = excluded.data, updated_at = datetime('now')",
            (result.claim_id, result.verdict.value, result.model_dump_json()),
        )
        _db().commit()


def get_run(claim_id: str) -> RunResult | None:
    row = _db().execute("SELECT data FROM runs WHERE claim_id = ?", (claim_id,)).fetchone()
    return RunResult.model_validate_json(row[0]) if row else None


def verdict_map() -> dict[str, str]:
    return dict(_db().execute("SELECT claim_id, verdict FROM runs").fetchall())


def contract_read_map() -> dict[str, dict]:
    """claim id → the latest run's read of the contract value (both sides of
    VAT, and whether the base was derived), pulled straight out of the stored
    JSON so the claims list does not load every run."""
    rows = _db().execute(
        "SELECT claim_id, json_extract(data, '$.extracted.contract.value_base'), "
        "json_extract(data, '$.extracted.contract.value_with_vat'), "
        "json_extract(data, '$.extracted.contract.value_base_derived'), "
        "json_extract(data, '$.extracted.contract.source_file'), "
        "json_extract(data, '$.extracted.contract.page') FROM runs "
        "WHERE json_extract(data, '$.extracted.contract') IS NOT NULL"
    ).fetchall()
    return {
        cid: {"value_base": base or 0.0, "value_with_vat": total or 0.0, "value_base_derived": bool(derived), "source_file": src or "", "page": page or 0}
        for cid, base, total, derived, src, page in rows
        if (base or 0) > 0 or (total or 0) > 0
    }


# ---------------------------------------------------------------- progress
def set_progress(claim_id: str, step: int) -> None:
    with _lock:
        _db().execute(
            "INSERT INTO progress(claim_id, step) VALUES(?, ?) "
            "ON CONFLICT(claim_id) DO UPDATE SET step = excluded.step, "
            "updated_at = datetime('now')",
            (claim_id, step),
        )
        _db().commit()


def get_progress(claim_id: str) -> int:
    row = _db().execute("SELECT step FROM progress WHERE claim_id = ?", (claim_id,)).fetchone()
    return row[0] if row else 0


def progress_map() -> dict[str, int]:
    return dict(_db().execute("SELECT claim_id, step FROM progress").fetchall())


# -------------------------------------------------------------- file reads
# The model's read of ONE staged file, kept on the claim so the cumulative
# gate runs read each document once, not once per step. Keyed by the file's
# content, name, document type and the reader's settings (extraction/reads.py):
# a replaced file, a renamed one, or a changed prompt reads afresh. This is
# per claim on purpose — never a cache shared across claims.
def save_file_read(claim_id: str, file_key: str, data: str) -> None:
    with _lock:
        _db().execute(
            "INSERT INTO file_reads(claim_id, file_key, data) VALUES(?, ?, ?) "
            "ON CONFLICT(claim_id, file_key) DO UPDATE SET data = excluded.data, created_at = datetime('now')",
            (claim_id, file_key, data),
        )
        _db().commit()


def get_file_read(claim_id: str, file_key: str) -> str | None:
    row = _db().execute("SELECT data FROM file_reads WHERE claim_id = ? AND file_key = ?", (claim_id, file_key)).fetchone()
    return row[0] if row else None


def prune_file_reads(claim_id: str, keep: set[str]) -> None:
    """Drop the reads of files no longer staged on the claim."""
    with _lock:
        rows = _db().execute("SELECT file_key FROM file_reads WHERE claim_id = ?", (claim_id,)).fetchall()
        stale = [k for (k,) in rows if k not in keep]
        for k in stale:
            _db().execute("DELETE FROM file_reads WHERE claim_id = ? AND file_key = ?", (claim_id, k))
        if stale:
            _db().commit()


# The read made when the reviewer PICKED a file (the wizard's suggestions),
# parked until the same file is staged on a claim and its first run adopts
# it. One pick = one read: adopting removes it, and a row nobody claimed
# within an hour is swept.
def save_prefill_read(file_key: str, data: str) -> None:
    with _lock:
        _db().execute(
            "INSERT INTO prefill_reads(file_key, data) VALUES(?, ?) "
            "ON CONFLICT(file_key) DO UPDATE SET data = excluded.data, created_at = datetime('now')",
            (file_key, data),
        )
        _db().commit()


def pop_prefill_read(file_key: str) -> str | None:
    with _lock:
        row = _db().execute("SELECT data FROM prefill_reads WHERE file_key = ?", (file_key,)).fetchone()
        if row:
            _db().execute("DELETE FROM prefill_reads WHERE file_key = ?", (file_key,))
            _db().commit()
    return row[0] if row else None


def sweep_prefill_reads(max_age_seconds: int = 3600) -> None:
    with _lock:
        _db().execute(
            "DELETE FROM prefill_reads WHERE created_at < datetime('now', ?)",
            (f"-{int(max_age_seconds)} seconds",),
        )
        _db().commit()
