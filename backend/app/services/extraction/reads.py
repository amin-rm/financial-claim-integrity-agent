"""One read per staged file, kept on the claim.

The guided review runs the gates cumulatively — step 3 runs steps 1-3, step 5
runs everything — and the extractor used to read every staged file on every
run. With the content cache off (a wrong read must never outlive the file it
came from), a 100-page contract was read at the step-2 pick, then again at
each of the four runs: five reads, four of them of an unchanged file.

This module keeps the model's read of each staged file ON THE CLAIM:

  • a run reads only the files it has no read for, and remembers those;
  • the read made when the reviewer picked the file (the wizard's
    suggestions, /extract/*) is parked by content and adopted by the first
    run that finds the same file staged — pick and run are ONE read, so the
    suggestion the reviewer confirmed is the value the gates check;
  • a replaced file (different bytes, or a different name), or a changed
    prompt / model / reader setting, reads afresh; a re-pick reads afresh
    (the pick's read replaces the parked one).

Nothing is shared across claims: the key includes the claim, and a parked
pick read is consumed by the claim that adopts it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from app.services import store

logger = logging.getLogger(__name__)


def file_key(path: Path, doc_type: str, *, data: bytes | None = None) -> str:
    """Content + staged name + document type + reader stamp. The name is part
    of it because every value in a read is tagged with its source file for the
    evidence viewer; the document type because it is a hint in the prompt."""
    from app.services.extraction.gpt_vision import read_stamp

    h = hashlib.sha256()
    h.update(data if data is not None else path.read_bytes())
    h.update(b"\x00")
    h.update(path.name.encode("utf-8"))
    h.update(b"\x00")
    h.update(doc_type.encode("utf-8"))
    h.update(b"\x00")
    h.update(read_stamp().encode("utf-8"))
    return h.hexdigest()


def _loads(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("docs"), dict) else None


def park_pick_read(path: Path, doc_type: str, read: dict[str, Any]) -> None:
    """Remember the read made at pick time until the file is staged on a claim."""
    try:
        store.save_prefill_read(file_key(path, doc_type), json.dumps(read, ensure_ascii=False))
    except Exception:
        logger.warning("could not park the pick read of %s", path.name, exc_info=True)


def recall(claim_id: str, key: str, path: Path) -> dict[str, Any] | None:
    """The claim's read of this file; failing that, the parked pick read of
    the same file, which becomes the claim's from now on."""
    read = _loads(store.get_file_read(claim_id, key))
    if read is not None:
        return read
    read = _loads(store.pop_prefill_read(key))
    if read is not None:
        logger.info("claim %s: adopting the pick-time read of %s", claim_id, path.name)
        remember(claim_id, key, read)
    return read


def remember(claim_id: str, key: str, read: dict[str, Any]) -> None:
    try:
        store.save_file_read(claim_id, key, json.dumps(read, ensure_ascii=False))
    except Exception:
        logger.warning("could not keep the read for claim %s", claim_id, exc_info=True)


def forget_others(claim_id: str, keep: set[str]) -> None:
    """Reads of files no longer staged on the claim go with them."""
    try:
        store.prune_file_reads(claim_id, keep)
    except Exception:
        logger.warning("could not prune the reads of claim %s", claim_id, exc_info=True)


def sweep_parked() -> None:
    try:
        store.sweep_prefill_reads()
    except Exception:
        pass
