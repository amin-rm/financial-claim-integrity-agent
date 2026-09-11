"""Attachment identification — the deterministic safety net.

The GPT classification path needs network; these tests pin the behavior that
must hold WITHOUT it: every upload comes back classified (filename heuristic),
so the pre-finance flow never dies in a demo.
"""

from app.services.extraction.attachments import classify_attachments, entries_from_raw, heuristic_doc_key, refile_detection


def test_heuristic_identifies_demo_vendor_files():
    cases = {
        "CR-Alwaha-1010777045.pdf": "commercial registration",
        # real vendor-file namings: bare CR token, any separator
        "CR Safari 1010034600.pdf": "commercial registration",
        "Att 1_ILF - CR - Valid until 08.06.2025 - Arabic.pdf": "commercial registration",
        "Company CR Contracting-Arabic.pdf": "commercial registration",  # 'Contracting' must not win
        "شهادة_السجل_التجاري_شركة_بزار_نجد[1].pdf": "commercial registration",
        "سجل-تجاري-شركة-تكثير-المحدودة.pdf": "commercial registration",
        "crystal facilities profile.pdf": "other",  # 'cr' inside a word never trips
        "Zakat-Alwaha-Certificate.pdf": "zakat certificate",
        "GOSI-Alwaha-Certificate.pdf": "gosi certificate",
        "AwardLetter-Alwaha-26400871.pdf": "award letter",
        "WorkCommencement-Alwaha-RFQ26-042.pdf": "work commencement",
        "random-scan-001.pdf": "other",
    }
    for name, expected in cases.items():
        assert heuristic_doc_key(name) == expected, name


def test_unreadable_uploads_still_classified_by_filename():
    """OCR produced nothing readable -> pure heuristic fallback, no model call."""
    detected = classify_attachments([("Zakat-Alwaha-Certificate.pdf", ""), ("mystery.pdf", "")])
    assert [d.doc_key for d in detected] == ["zakat certificate", "other"]
    assert all(d.fields == {} for d in detected)


def test_bundle_scan_yields_one_detection_per_document():
    """One 'شهادات' bundle PDF -> zakat + CR + ..., each with its own page.
    Client-observed 2026-09-01: a 7-page bundle (zakat p1, chamber p2, CR p3,
    saudization p4 ...) must not collapse into a single 'zakat' detection."""
    raw = {"documents": [
        {"doc_key": "zakat certificate", "page": 1, "fields": {"reference_no": "1027150932"}},
        {"doc_key": "commercial registration", "page": 3, "fields": {"cr_number": "7031884471"}},
        {"doc_key": "zakat certificate", "page": 5, "fields": {}},  # duplicate type: first wins
        {"doc_key": "iban letter", "page": 7, "fields": {}},  # unknown key: dropped
    ]}
    dets = entries_from_raw(raw, "شهادات شركة  البيت.pdf")
    assert [(d.doc_key, d.page) for d in dets] == [("zakat certificate", 1), ("commercial registration", 3)]
    # 7031884471 is that vendor's unified national number (the 2025-format
    # certificate prints nothing else) — filed by its format, not the slot.
    assert dets[1].fields == {"unified_number": "7031884471"}
    assert all(d.file_name == "شهادات شركة  البيت.pdf" for d in dets)


def test_legacy_single_object_output_still_parses():
    dets = entries_from_raw({"doc_key": "gosi certificate", "page": 1, "fields": {"reference_no": "115318877"}}, "gosi.pdf")
    assert [(d.doc_key, d.page) for d in dets] == [("gosi certificate", 1)]


def test_identifier_of_the_wrong_shape_is_not_stored():
    # VRM-900001: the award letter prints no CR; the reader filed the postal
    # code (11437) as cr_number. A 5-digit number is not a CR number.
    raw = {"documents": [{"doc_key": "award letter", "page": 1, "fields": {
        "vendor_name_ar": "شركة الواحة للمقاولات", "cr_number": "11437", "reference_no": "2611903"}}]}
    [det] = entries_from_raw(raw, "award.pdf")
    assert "cr_number" not in det.fields
    assert det.fields["reference_no"] == "2611903"
    # the real thing, in either digit script, stays; a 14-digit "VAT number" goes
    raw = {"documents": [{"doc_key": "commercial registration", "page": 1, "fields": {
        "cr_number": "١٠١٠٢٠٤٦٣١", "vat_number": "31012239350003"}}]}
    [det] = entries_from_raw(raw, "cr.pdf")
    assert det.fields["cr_number"] == "١٠١٠٢٠٤٦٣١"
    assert "vat_number" not in det.fields


def test_unified_number_is_filed_by_format_whatever_the_label():
    # VRM-900002: the 2026 CR certificate prints only the unified national
    # number (7003145926) — the reader put it in cr_number.
    raw = {"documents": [{"doc_key": "commercial registration", "page": 1, "fields": {"cr_number": "7003145926"}}]}
    [det] = entries_from_raw(raw, "cr.pdf")
    assert det.fields == {"unified_number": "7003145926"}
    # the zakat certificate prints both; swapped slots are put right, digits untouched
    raw = {"documents": [{"doc_key": "zakat certificate", "page": 1, "fields": {
        "cr_number": "٧٠٠٣١٤٥٩٢٦", "unified_number": "١٠١٠٣٨٨١٢٠"}}]}
    [det] = entries_from_raw(raw, "zakat.pdf")
    assert det.fields == {"unified_number": "٧٠٠٣١٤٥٩٢٦", "cr_number": "١٠١٠٣٨٨١٢٠"}


def test_scan_witness_uses_page_ocr_and_stops_once_placed(monkeypatch):
    from pathlib import Path

    from app.services.extraction import attachments, locate

    # The Ministry of Commerce certificate of VRM-900001: a QR card (p1), the
    # certificate (p2, رقم المنشأة in Arabic-Indic digits), a third page.
    ocr = {
        1: "رمزك التجاري\nالسجل التجاري: 1010204631\nwww.mc.gov.sa 11162 4444",
        2: "الرقم الموحد : ٧٠٠١١٨٨٢٤٥\nرقم المنشأة : ١٠١٠٢٠٤٦٣١\nالرمز البريدي : ١١٣٢٤\nص.ب : ٢٢٥٠٢\nهاتف : ٠١١٤٤٥٥٦٦٧",
    }
    calls: list[int] = []

    def fake_page_text(path: Path, page: int) -> str:
        calls.append(page)
        return ocr.get(page, "")

    monkeypatch.setattr(locate, "page_text", fake_page_text)
    # ٢ read as ٧: the printed number is the one thing that close in the OCR
    out, status = attachments._scan_witness(Path("cr.pdf"), 2, 3, {"cr_number": "1010724631", "issue_date": "1446/06/20"})
    assert out["cr_number"] == "1010204631" and out["issue_date"] == "1446/06/20"
    assert status == {"cr_number": "corrected", "issue_date": "unconfirmed"}  # a Hijri date is never witnessed
    # a correct read is confirmed on the cited page alone — no neighbour OCR
    calls.clear()
    out, status = attachments._scan_witness(Path("cr.pdf"), 2, 3, {"cr_number": "١٠١٠٢٠٤٦٣١"})
    assert out["cr_number"] == "١٠١٠٢٠٤٦٣١" and status == {"cr_number": "printed"} and calls == [2]
    # the document's own number is witnessed too (the award letter incident)
    calls.clear()
    out, status = attachments._scan_witness(Path("cr.pdf"), 2, 3, {"reference_no": "7001188245"})
    assert out == {"reference_no": "7001188245"} and status == {"reference_no": "printed"} and calls == [2]
    # nothing a rule compares = no OCR at all
    calls.clear()
    assert attachments._scan_witness(Path("cr.pdf"), 2, 3, {"vendor_name_ar": "شركة"}) == ({"vendor_name_ar": "شركة"}, {})
    assert calls == []
    # OCR unavailable: the read stands, every compared field unconfirmed
    monkeypatch.setattr(locate, "page_text", lambda path, page: (_ for _ in ()).throw(RuntimeError("CU not configured")))
    out, status = attachments._scan_witness(Path("award.pdf"), 1, 1, {"reference_no": "25128643", "contract_no": "RFQ24/117"})
    assert out == {"reference_no": "25128643", "contract_no": "RFQ24/117"}
    assert status == {"reference_no": "unconfirmed", "contract_no": "unconfirmed"}


def test_scan_witness_settles_the_award_letters_own_number(monkeypatch):
    """2026-09-08, VRM-900010: the scanned award letter's number was read
    25128643 where the page prints 25218643 — a transposition nothing
    witnessed, and the package rule rejected a genuine claim. The letter's
    page OCR is the witness now, for its number, its tender and its amount."""
    from pathlib import Path

    from app.services.extraction import attachments, locate

    ocr = "بيان رقم 25218643\nالتاريخ 2024-09-19\nترسية المنافسة RFQ24/117\nبقيمة 8,050,000.00 ريال شامل ضريبة القيمة المضافة\nلمدة 18 شهراً\nص.ب 11437 هاتف 0114455667"
    monkeypatch.setattr(locate, "page_text", lambda path, page: ocr)
    fields = {"reference_no": "25128643", "contract_no": "RFQ24/117", "contract_value_with_vat": "8,500,000.00", "issue_date": "2024-09-19", "term_months": "18"}
    out, status = attachments._scan_witness(Path("award.pdf"), 1, 1, fields)
    assert out["reference_no"] == "25218643" and status["reference_no"] == "corrected"
    assert out["contract_value_with_vat"] == "8050000.00" and status["contract_value_with_vat"] == "corrected"
    assert status["contract_no"] == "printed" and status["issue_date"] == "printed"
    assert "term_months" not in status and out["term_months"] == "18"


def test_contract_package_fields_survive_the_read():
    """The award letter and the commencement minutes describe the contract:
    those fields are kept as printed (no identifier-shape filtering applies
    to them), alongside the identity fields."""
    raw = {"documents": [
        {"doc_key": "work commencement", "page": 1, "fields": {
            "vendor_name_ar": "شركة المثال للخدمات", "reference_no": "", "issue_date": "2025-01-01",
            "commencement_date": "2025-01-01", "award_letter_no": "2410557", "contract_no": "P RFQ24/117",
            "contract_value_with_vat": "8050000.00", "term_months": "", "cr_number": "12333",  # a postal code, not a CR
        }},
    ]}
    (d,) = entries_from_raw(raw, "minutes.pdf")
    assert d.doc_key == "work commencement" and d.page == 1
    assert d.fields == {
        "vendor_name_ar": "شركة المثال للخدمات", "issue_date": "2025-01-01", "commencement_date": "2025-01-01",
        "award_letter_no": "2410557", "contract_no": "P RFQ24/117", "contract_value_with_vat": "8050000.00",
    }


def test_nothing_recognized_parses_to_empty():
    assert entries_from_raw({"documents": [{"doc_key": "other", "page": 1}]}, "x.pdf") == []
    assert entries_from_raw({"doc_key": "other"}, "x.pdf") == []
    assert entries_from_raw("garbage", "x.pdf") == []


def test_a_stored_detection_is_refiled_by_format_with_its_witness():
    """VRM-900004 on the live server: the CR certificate was identified on
    2026-09-02, before numbers were filed by format, so its 2025-format
    number (7…) sat in cr_number and the format rule flagged it on every
    re-run. Re-filing moves the value — and its witness status — to
    unified_number; a detection already in shape is returned untouched."""
    from app.domain.models import DetectedAttachment

    old = DetectedAttachment(
        file_name="سجل صناع (2).pdf", doc_key="commercial registration", page=1,
        fields={"cr_number": "7030999093", "vendor_name_ar": "صناع القيمة", "issue_date": "2025-06-01"},
        witness={"cr_number": "printed", "issue_date": "unconfirmed"},
    )
    new = refile_detection(old)
    assert new.fields == {"unified_number": "7030999093", "vendor_name_ar": "صناع القيمة", "issue_date": "2025-06-01"}
    assert new.witness == {"unified_number": "printed", "issue_date": "unconfirmed"}
    assert old.fields["cr_number"] == "7030999093"  # the stored record is not mutated in place

    fine = DetectedAttachment(file_name="zakat.pdf", doc_key="zakat certificate", fields={"cr_number": "1010829113"}, witness={"cr_number": "printed"})
    assert refile_detection(fine) is fine

    # a value of no official shape is dropped, and its witness with it
    junk = DetectedAttachment(file_name="award.pdf", doc_key="award letter", fields={"cr_number": "11437"}, witness={"cr_number": "printed"})
    assert refile_detection(junk).fields == {} and refile_detection(junk).witness == {}
