"""The `gpt` extractor engine: GPT vision reads -> merge -> reconcile.

Speed comes from shape, not from a faster model: every file and every chunk
of the claim is one independent call, all in flight together, at LOW
reasoning effort. A 76-page scanned contract reads in ~35 s wall-clock
(chunks of 10-20 pages in parallel), a one-page invoice in ~7 s — and a
cumulative gate run that adds one document reads only that document: every
staged file's read is kept on the claim (extraction/reads.py), and the read
made when the reviewer picked the file is the one the runs use.

Azure CU is not called here at all; see extraction/locate.py for the only
remaining CU use (one-page polygons for the evidence viewer).
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.domain.models import Claim, ClaimDocuments
from app.services.extraction import reads as reads_store
from app.services.extraction.common import inject_qr, merge_erp
from app.services.extraction.gpt_vision import merge_reads, read_files, to_documents
from app.services.extraction.reconcile import reconcile

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[4]

# Merge priority: the file staged for a document type is the authority for
# that type's header; later files only fill gaps (a contract that also prints
# an invoice-like summary must not override the invoice; a change order that
# restates the contract value comes after the contract itself).
_PRIORITY = {"invoice": 0, "contract_boq": 1, "change_order": 2, "coc": 3, "delivery_note": 4, "other": 5}

# The commencement minutes (محضر بدء الأعمال) are filed as a pre-finance
# attachment and identified at upload time, outside the claim read. They ARE
# the event a "from the commencement notice" term runs from — the primary
# record, ahead of the COC's restatement of the same date.
_ATTACHMENT_ANCHORS = {"work commencement": "commencement_date"}


def attachment_anchors(claim: Claim, anchors: dict) -> dict:
    """The reads' anchors, with the dated attachments added first."""
    out: dict = {}
    for a in claim.documents.detected_attachments:
        key = _ATTACHMENT_ANCHORS.get(a.doc_key)
        if not key or key in out:
            continue
        d = str(a.fields.get("commencement_date") or a.fields.get("issue_date") or "").strip()
        if d:
            out[key] = {"date": d, "page": a.page, "source_file": a.file_name, "document": a.doc_key}
    for k, v in anchors.items():
        out.setdefault(k, v)
    return out


class GptVisionExtractor:
    def extract(self, claim: Claim) -> ClaimDocuments:
        # Pre-finance attachment files are identified at upload time
        # (extraction/attachments.py) — not part of the claim-structuring read.
        files = [
            (f, PROJECT_ROOT / f.path)
            for f in claim.source_files
            if not f.doc_type.startswith("attachment")
        ]
        missing = [str(p) for _, p in files if not p.exists()]
        if missing:
            raise FileNotFoundError(f"claim {claim.id}: staged files not found: {missing}")
        if not files:
            return claim.documents  # nothing staged — the documents exist only as ERP data

        files.sort(key=lambda fp: _PRIORITY.get(fp[0].doc_type, 9))
        # Each file is read ONCE per claim: a run reads only the files it has
        # no read for (a pick-time read counts), and keeps what it read for
        # the runs of the later steps. See extraction/reads.py.
        keys = [reads_store.file_key(path, meta.doc_type) for meta, path in files]
        reads: list[dict | None] = [reads_store.recall(claim.id, k, path) for k, (_, path) in zip(keys, files)]
        pending = [i for i, r in enumerate(reads) if r is None]
        if pending:
            logger.info(
                "claim %s: reading %d of %d staged file(s): %s",
                claim.id, len(pending), len(files), ", ".join(files[i][1].name for i in pending),
            )
            fresh = read_files([(files[i][1], files[i][0].doc_type) for i in pending])
            for i, r in zip(pending, fresh):
                reads[i] = r
                if r is not None:
                    reads_store.remember(claim.id, keys[i], r)
        reads_store.forget_others(claim.id, set(keys))
        ok = [r for r in reads if r]
        for (meta, path), r in zip(files, reads):
            if r is None:
                logger.warning("GPT reader produced nothing for %s (%s)", path.name, meta.doc_type)
        if not ok:
            raise RuntimeError(f"claim {claim.id}: the GPT reader produced nothing readable")

        merged = merge_reads(ok)
        extracted = to_documents(merged)
        extracted = reconcile(extracted, attachment_anchors(claim, merged.get("anchors") or {}))

        inject_qr(extracted, [p for m, p in files if m.doc_type == "invoice" and p.suffix.lower() == ".pdf"])
        return merge_erp(extracted, claim)
