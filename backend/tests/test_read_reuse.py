"""A staged file is read once per claim: the cumulative gate runs reuse the
read of every unchanged file, the pick-time read (the wizard's suggestions)
is the run's read, and a replaced file, a renamed file or a changed reader
setting reads afresh. Nothing is shared across claims."""

import shutil
import uuid

from fastapi.testclient import TestClient

from app.domain.models import Claim, ClaimFile
from app.services import store, submissions
from app.services.extraction import gpt_extractor, gpt_vision, reads
from app.services.extraction.gpt_extractor import GptVisionExtractor

PROJECT_ROOT = submissions.PROJECT_ROOT


def _read(**docs) -> dict:
    return {"docs": docs, "anchors": {}}


def _stage(tmp_dir, name: str, data: bytes, doc_type: str) -> ClaimFile:
    p = tmp_dir / name
    p.write_bytes(data)
    return ClaimFile(path=str(p.relative_to(PROJECT_ROOT)).replace("\\", "/"), doc_type=doc_type)


class _Reader:
    """Stands in for gpt_vision.read_files: records what it was asked to read."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, files):
        self.calls.append([p.name for p, _ in files])
        out = []
        for p, doc_type in files:
            if doc_type == "contract_boq":
                out.append(_read(contract={"contract_no": "C-1", "page": 1, "source_file": p.name}))
            else:
                out.append(_read(coc={"coc_no": "COC-1", "page": 1, "source_file": p.name}))
        return out


def test_each_staged_file_is_read_once_per_claim(monkeypatch):
    tmp_dir = PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    tmp_dir.mkdir(parents=True)
    try:
        reader = _Reader()
        monkeypatch.setattr(gpt_extractor, "read_files", reader)
        claim = Claim(id="VRM-1", origin="submitted", source_files=[
            _stage(tmp_dir, "contract.pdf", b"%PDF contract v1", "contract_boq"),
            _stage(tmp_dir, "coc.pdf", b"%PDF coc v1", "coc"),
        ])
        ex = GptVisionExtractor()

        docs = ex.extract(claim)
        assert docs.contract.contract_no == "C-1" and docs.coc.coc_no == "COC-1"
        assert reader.calls == [["contract.pdf", "coc.pdf"]]

        # The step-3/4/5 runs: nothing changed, nothing is read again.
        docs = ex.extract(claim)
        docs = ex.extract(claim)
        assert reader.calls == [["contract.pdf", "coc.pdf"]]
        assert docs.contract.contract_no == "C-1" and docs.coc.coc_no == "COC-1"

        # A replaced COC (same name, new bytes): only the COC is read, and
        # the old read is gone with the old file.
        old_key = reads.file_key(tmp_dir / "coc.pdf", "coc")
        (tmp_dir / "coc.pdf").write_bytes(b"%PDF coc v2")
        ex.extract(claim)
        assert reader.calls[-1] == ["coc.pdf"] and len(reader.calls) == 2
        assert store.get_file_read("VRM-1", old_key) is None

        # A renamed identical file reads afresh: every value in a read names
        # its source file for the evidence viewer.
        (tmp_dir / "contract-final.pdf").write_bytes(b"%PDF contract v1")
        claim.source_files[0] = ClaimFile(path=claim.source_files[0].path.replace("contract.pdf", "contract-final.pdf"), doc_type="contract_boq")
        docs = ex.extract(claim)
        assert reader.calls[-1] == ["contract-final.pdf"]
        assert docs.contract.source_file == "contract-final.pdf"

        # Another claim with the very same files reads them itself.
        other = Claim(id="VRM-2", origin="submitted", source_files=list(claim.source_files))
        ex.extract(other)
        assert reader.calls[-1] == ["contract-final.pdf", "coc.pdf"]
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_pick_time_read_is_the_runs_read(monkeypatch):
    tmp_dir = PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    tmp_dir.mkdir(parents=True)
    try:
        reader = _Reader()
        monkeypatch.setattr(gpt_extractor, "read_files", reader)
        f = _stage(tmp_dir, "contract.pdf", b"%PDF contract", "contract_boq")
        # What /extract/boq read when the reviewer picked the file — with a
        # value a fresh read would not produce, to prove which one the run used.
        reads.park_pick_read(tmp_dir / "contract.pdf", "contract_boq", _read(contract={"contract_no": "PICKED", "page": 1, "source_file": "contract.pdf"}))

        claim = Claim(id="VRM-3", origin="submitted", source_files=[f])
        docs = GptVisionExtractor().extract(claim)
        assert docs.contract.contract_no == "PICKED"
        assert reader.calls == []
        # Consumed: a later claim staging the same file gets its own read.
        assert store.pop_prefill_read(reads.file_key(tmp_dir / "contract.pdf", "contract_boq")) is None

        # A re-pick replaces the parked read; the run adopts the newest.
        reads.park_pick_read(tmp_dir / "contract.pdf", "contract_boq", _read(contract={"contract_no": "REPICKED", "page": 1, "source_file": "contract.pdf"}))
        other = Claim(id="VRM-4", origin="submitted", source_files=[f])
        assert GptVisionExtractor().extract(other).contract.contract_no == "REPICKED"
        assert reader.calls == []
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_changed_reader_settings_read_the_file_afresh(monkeypatch):
    tmp_dir = PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    tmp_dir.mkdir(parents=True)
    try:
        reader = _Reader()
        monkeypatch.setattr(gpt_extractor, "read_files", reader)
        claim = Claim(id="VRM-5", origin="submitted", source_files=[_stage(tmp_dir, "coc.pdf", b"%PDF coc", "coc")])
        ex = GptVisionExtractor()
        ex.extract(claim)
        ex.extract(claim)
        assert len(reader.calls) == 1
        # A new prompt / model / chunking: the stamp changes, the file is re-read.
        monkeypatch.setattr(gpt_vision, "read_stamp", lambda **kw: "another-model-or-prompt")
        ex.extract(claim)
        assert len(reader.calls) == 2
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_extract_endpoints_park_the_read_for_the_run(monkeypatch):
    from app.api import routes

    upload_dir = PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    monkeypatch.setattr(submissions, "UPLOAD_DIR", upload_dir)

    class _GptSettings:
        extractor_engine = "gpt"

    monkeypatch.setattr(routes, "get_settings", lambda: _GptSettings())
    monkeypatch.setattr(gpt_vision, "read_file", lambda path, doc_type, **kw: _read(invoice={"invoice_no": "INV-9", "total_with_vat": 100.0, "page": 1, "source_file": path.name}))
    monkeypatch.setattr(gpt_vision, "read_files", lambda files: [_read(contract={"contract_no": "C-9", "page": 1, "source_file": p.name}) for p, _ in files])
    try:
        client = TestClient(app_for_tests())
        r = client.post("/api/extract/invoice", files={"invoice": ("inv.pdf", b"%PDF inv", "application/pdf")})
        assert r.status_code == 200 and r.json()["invoice"]["invoice_no"] == "INV-9"
        r = client.post("/api/extract/boq", files=[("contract_boq", ("c.pdf", b"%PDF c", "application/pdf"))])
        assert r.status_code == 200 and r.json()["contract"]["contract_no"] == "C-9"

        # Parked under the key the run will compute for the staged copy
        # (same bytes, same staged name, same document type).
        staged = upload_dir / "VRM-x"
        staged.mkdir(parents=True)
        (staged / "inv.pdf").write_bytes(b"%PDF inv")
        (staged / "c.pdf").write_bytes(b"%PDF c")
        assert store.pop_prefill_read(reads.file_key(staged / "inv.pdf", "invoice")) is not None
        assert store.pop_prefill_read(reads.file_key(staged / "c.pdf", "contract_boq")) is not None
        # The prefill copies themselves were discarded, as before.
        assert not any((upload_dir / "_prefill").glob("*/*")) if (upload_dir / "_prefill").exists() else True
    finally:
        shutil.rmtree(upload_dir, ignore_errors=True)


def app_for_tests():
    from app.main import app

    return app
