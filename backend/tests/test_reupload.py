"""Re-uploading a document on a wizard step must replace the previous one —
record and staged file — so the next run reads only the new document."""

import json
import shutil
import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.services import submissions


def _files(claim: dict, doc_type: str) -> list[str]:
    return [f["path"] for f in claim["source_files"] if f["doc_type"] == doc_type]


def test_reupload_replaces_slot_and_stale_file(monkeypatch):
    # Staged paths are stored relative to PROJECT_ROOT, so the throwaway
    # upload dir must live under it.
    upload_dir = submissions.PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    monkeypatch.setattr(submissions, "UPLOAD_DIR", upload_dir)
    client = TestClient(app)

    created = client.post(
        "/api/submissions",
        data={"invoice_no": "INV-1"},
        files={"invoice": ("inv_v1.pdf", b"%PDF-1", "application/pdf")},
    ).json()
    cid = created["id"]
    old_invoice = submissions.PROJECT_ROOT / _files(created, "invoice")[0]
    assert old_invoice.is_file()

    # Step 1 re-upload (different file name): one invoice slot, old file gone.
    updated = client.post(
        f"/api/submissions/{cid}",
        files={"invoice": ("inv_v2.pdf", b"%PDF-2", "application/pdf")},
    ).json()
    assert [p.rsplit("/", 1)[-1] for p in _files(updated, "invoice")] == ["inv_v2.pdf"]
    assert not old_invoice.exists()

    # Steps 2/3: BoQ replaces BoQ; a delivery note supersedes a COC.
    client.post(f"/api/submissions/{cid}", files={"contract_boq": ("boq_a.pdf", b"a", "application/pdf")})
    client.post(f"/api/submissions/{cid}", files={"coc": ("coc.pdf", b"c", "application/pdf")})
    updated = client.post(
        f"/api/submissions/{cid}",
        files={
            "contract_boq": ("boq_b.pdf", b"b", "application/pdf"),
            "delivery_note": ("dn.pdf", b"d", "application/pdf"),
        },
    ).json()
    assert len(_files(updated, "contract_boq")) == 1
    assert _files(updated, "contract_boq")[0].endswith("boq_b.pdf")
    assert _files(updated, "coc") == []
    assert len(_files(updated, "delivery_note")) == 1

    # Step 2 takes a SET of contract/BoQ files (contract + BoQ + appendix),
    # fused by the extractor; a later set replaces the whole previous set.
    updated = client.post(
        f"/api/submissions/{cid}",
        files=[
            ("contract_boq", ("contract.pdf", b"c", "application/pdf")),
            ("contract_boq", ("boq.pdf", b"q", "application/pdf")),
        ],
    ).json()
    assert sorted(p.rsplit("/", 1)[-1] for p in _files(updated, "contract_boq")) == ["boq.pdf", "contract.pdf"]
    updated = client.post(
        f"/api/submissions/{cid}", files={"contract_boq": ("combined.pdf", b"x", "application/pdf")}
    ).json()
    assert [p.rsplit("/", 1)[-1] for p in _files(updated, "contract_boq")] == ["combined.pdf"]

    # Step 5: "other" uploads replace, not accumulate.
    client.post(f"/api/submissions/{cid}", files=[("other", ("o1.pdf", b"1", "application/pdf"))])
    updated = client.post(
        f"/api/submissions/{cid}", files=[("other", ("o2.pdf", b"2", "application/pdf"))]
    ).json()
    assert len(_files(updated, "other")) == 1

    # Only the live files remain on disk.
    names = sorted(p.name for p in (upload_dir / cid).iterdir())
    assert names == ["combined.pdf", "dn.pdf", "inv_v2.pdf", "o2.pdf"]
    shutil.rmtree(upload_dir.parent, ignore_errors=True)


def test_partial_reupload_keeps_the_rest_of_the_vendor_file(monkeypatch):
    """VRM-900001 retest: on "adjust and rerun" the reviewer replaced ONE
    attachment and kept the others — the run must still see the whole vendor
    file, and a document removed from the list goes even with no upload."""
    upload_dir = submissions.PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    monkeypatch.setattr(submissions, "UPLOAD_DIR", upload_dir)
    client = TestClient(app)
    pdf = "application/pdf"
    cid = client.post("/api/submissions", files=[("invoice", ("inv.pdf", b"i", pdf))]).json()["id"]

    def det(name: str, key: str, **fields: str) -> dict:
        return {"file_name": name, "doc_key": key, "fields": fields, "page": 1}

    first = [
        det("award (1).pdf", "award letter", reference_no="0000"),
        det("cr.pdf", "commercial registration", cr_number="1010204631"),
        det("zakat.pdf", "zakat certificate"),
    ]
    claim = client.post(
        f"/api/submissions/{cid}",
        data={"detected_attachments": json.dumps(first, ensure_ascii=False)},
        files=[("attachment_docs", (d["file_name"], b"x", pdf)) for d in first],
    ).json()
    assert claim["documents"]["attachments"] == ["award letter", "commercial registration", "zakat certificate"]

    # Replace the award letter only; the other two are listed but not re-sent.
    second = [det("award (1).pdf", "award letter", reference_no="2611903"), first[1], first[2]]
    claim = client.post(
        f"/api/submissions/{cid}",
        data={"detected_attachments": json.dumps(second, ensure_ascii=False)},
        files=[("attachment_docs", ("award (1).pdf", b"y", pdf))],
    ).json()
    assert claim["documents"]["attachments"] == ["award letter", "commercial registration", "zakat certificate"]
    assert [d["file_name"] for d in claim["documents"]["detected_attachments"]] == ["cr.pdf", "zakat.pdf", "award (1).pdf"]
    assert (upload_dir / cid / "award _1_.pdf").read_bytes() == b"y"  # the new copy, under its staged name
    assert sorted(p.name for p in (upload_dir / cid).iterdir()) == ["award _1_.pdf", "cr.pdf", "inv.pdf", "zakat.pdf"]

    # Remove one without uploading anything: the list alone drives the file.
    claim = client.post(
        f"/api/submissions/{cid}",
        data={"detected_attachments": json.dumps(second[:2], ensure_ascii=False)},
    ).json()
    assert claim["documents"]["attachments"] == ["award letter", "commercial registration"]
    assert not (upload_dir / cid / "zakat.pdf").exists()
    shutil.rmtree(upload_dir.parent, ignore_errors=True)


def test_export_zips_matching_documents_only(monkeypatch):
    import io
    import zipfile

    upload_dir = submissions.PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    monkeypatch.setattr(submissions, "UPLOAD_DIR", upload_dir)
    client = TestClient(app)
    pdf = "application/pdf"
    cid = client.post(
        "/api/submissions",
        files=[
            ("invoice", ("INV-0342.pdf", b"i", pdf)),
            ("contract_boq", ("BoQ-RFQ26-042.pdf", b"b", pdf)),
            ("coc", ("COC-00342.pdf", b"c", pdf)),
            ("other", ("notes.pdf", b"o", pdf)),
        ],
    ).json()["id"]
    client.post(
        f"/api/submissions/{cid}",
        data={"detected_attachments": '[{"file_name":"cr.pdf","doc_key":"cr"}]'},
        files=[("attachment_docs", ("cr.pdf", b"cr", pdf))],
    )

    res = client.get(f"/api/claims/{cid}/export")
    assert res.status_code == 200
    assert res.headers["content-disposition"].endswith(f'"{cid}_matching_documents.zip"')
    names = sorted(zipfile.ZipFile(io.BytesIO(res.content)).namelist())
    assert names == sorted([f"{cid}_Invoice_INV-0342.pdf", "BoQ-RFQ26-042.pdf", f"{cid}_COC_COC-00342.pdf"])
    shutil.rmtree(upload_dir.parent, ignore_errors=True)


def test_change_order_slot_replaces_itself_and_survives_the_other_slots(monkeypatch):
    """Change orders are a set of their own at step 2: a new set replaces the
    old one; re-uploading the COC or the contract files leaves it alone; the
    export pack lists it."""
    import io
    import zipfile

    upload_dir = submissions.PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    monkeypatch.setattr(submissions, "UPLOAD_DIR", upload_dir)
    client = TestClient(app)
    pdf = "application/pdf"
    created = client.post(
        "/api/submissions",
        files=[
            ("invoice", ("INV-0342.pdf", b"i", pdf)),
            ("contract_boq", ("Contract-RFQ26-042.pdf", b"b", pdf)),
            ("change_order", ("CO-01.pdf", b"1", pdf)),
            ("change_order", ("CO-02.pdf", b"2", pdf)),
        ],
    ).json()
    cid = created["id"]
    assert sorted(p.rsplit("/", 1)[-1] for p in _files(created, "change_order")) == ["CO-01.pdf", "CO-02.pdf"]
    assert [p.rsplit("/", 1)[-1] for p in _files(created, "contract_boq")] == ["Contract-RFQ26-042.pdf"]

    # a new change-order set replaces the old one — record and files
    updated = client.post(f"/api/submissions/{cid}", files=[("change_order", ("CO-03.pdf", b"3", pdf))]).json()
    assert [p.rsplit("/", 1)[-1] for p in _files(updated, "change_order")] == ["CO-03.pdf"]
    assert not (upload_dir / cid / "CO-01.pdf").exists() and not (upload_dir / cid / "CO-02.pdf").exists()
    assert [p.rsplit("/", 1)[-1] for p in _files(updated, "contract_boq")] == ["Contract-RFQ26-042.pdf"]

    # re-uploading the COC keeps the change orders; so do new contract files
    updated = client.post(f"/api/submissions/{cid}", files={"coc": ("COC.pdf", b"c", pdf)}).json()
    assert [p.rsplit("/", 1)[-1] for p in _files(updated, "change_order")] == ["CO-03.pdf"]
    updated = client.post(
        f"/api/submissions/{cid}",
        files=[("contract_boq", ("Contract-v2.pdf", b"b2", pdf)), ("contract_boq", ("BoQ-v2.pdf", b"q2", pdf))],
    ).json()
    assert [p.rsplit("/", 1)[-1] for p in _files(updated, "change_order")] == ["CO-03.pdf"]
    assert sorted(p.rsplit("/", 1)[-1] for p in _files(updated, "contract_boq")) == ["BoQ-v2.pdf", "Contract-v2.pdf"]
    assert (upload_dir / cid / "CO-03.pdf").read_bytes() == b"3"

    # the export pack lists the change order next to the contract documents
    res = client.get(f"/api/claims/{cid}/export")
    names = sorted(zipfile.ZipFile(io.BytesIO(res.content)).namelist())
    assert names == sorted([f"{cid}_Invoice_INV-0342.pdf", "BoQ-v2.pdf", "Contract-v2.pdf", f"{cid}_ChangeOrder_CO-03.pdf", f"{cid}_COC_COC.pdf"])
    shutil.rmtree(upload_dir.parent, ignore_errors=True)


def test_extract_change_order_reads_the_slot_and_names_a_misfiled_document(monkeypatch):
    """/api/extract/change_order on the gpt engine (reader mocked): the
    orders read come back with their pages; a COC dropped into the slot
    comes back empty with looks_like naming it, so the wizard can say so."""
    from types import SimpleNamespace

    from app.api import routes
    from app.services.extraction import gpt_vision as gv

    upload_dir = submissions.PROJECT_ROOT / "backend" / ".test_uploads" / uuid.uuid4().hex
    monkeypatch.setattr(submissions, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(extractor_engine="gpt"))
    client = TestClient(app)
    pdf = "application/pdf"

    def fake_read_files(files):
        out = []
        for path, doc_type in files:
            assert doc_type == "change_order"
            if path.name.startswith("CO-"):
                read = gv.validate_read({"change_orders": [
                    {"co_no": path.stem, "co_date": "2026-07-01", "contract_no": "RFQ26/042", "po_no": "PO26-00214", "direction": "increase",
                     "amount_base": 62000.0, "amount_with_vat": 71300.0, "new_contract_value_base": 682000.0, "new_contract_value_with_vat": 784300.0,
                     "new_end_date": "", "subject_ar": "إضافة أعمال", "page": 1}]})
            else:
                read = gv.validate_read({"coc": {"coc_no": "COC-000000355", "claim_amount": 230000.0, "page": 1}})
            gv.stamp_source(read["docs"], path.name)  # what the real reader does on every file
            out.append(read)
        return out

    monkeypatch.setattr(gv, "read_files", fake_read_files)
    res = client.post("/api/extract/change_order", files=[("change_order", ("CO-01.pdf", b"1", pdf)), ("change_order", ("CO-02.pdf", b"2", pdf))])
    assert res.status_code == 200, res.text
    body = res.json()
    assert [c["co_no"] for c in body["change_orders"]] == ["CO-01", "CO-02"] and body["looks_like"] == ""
    assert body["change_orders"][0]["source_file"] == "CO-01.pdf" and body["change_orders"][0]["page"] == 1
    assert body["change_orders"][0]["amount_with_vat"] == 71300.0

    res = client.post("/api/extract/change_order", files=[("change_order", ("COC-Alwaha.pdf", b"c", pdf))])
    assert res.json() == {"change_orders": [], "looks_like": "coc"}
    assert not any((upload_dir / "_prefill").glob("*/*")) if (upload_dir / "_prefill").exists() else True  # prefill copies discarded
    shutil.rmtree(upload_dir.parent, ignore_errors=True)


def test_extract_change_order_is_null_on_the_mock_engine():
    client = TestClient(app)
    res = client.post("/api/extract/change_order", files=[("change_order", ("CO-01.pdf", b"1", "application/pdf"))])
    assert res.status_code == 200 and res.json() is None
