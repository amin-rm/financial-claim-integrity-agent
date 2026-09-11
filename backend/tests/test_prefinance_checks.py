"""Pre-finance identity / validity cross-checks — the mismatch layer over the
attachment extraction (ported from the prequalification agent's
declared-vs-printed validation-flag pattern: deterministic comparisons,
digit-script-normalised, skip rather than guess)."""

from app.domain.models import Claim, DetectedAttachment, InvoiceDoc, Severity
from app.services.extraction.attachments import witness_identity_fields
from app.services.rules.engine import CHECKS, run_rulepack


def _att(doc_key: str, **fields: str) -> DetectedAttachment:
    return DetectedAttachment(file_name=f"{doc_key}.pdf", doc_key=doc_key, fields=dict(fields))


def _claim(dets, invoice=None, vendor_name_ar="", claim_date="2026-06-01") -> Claim:
    c = Claim(id="VRM-TEST", vendor_name_ar=vendor_name_ar, claim_date=claim_date)
    c.documents.detected_attachments = list(dets)
    c.documents.invoice = invoice
    return c


# ── identity consistency across the vendor file ────────────────────────────


def test_identity_consistent_across_digit_scripts():
    claim = _claim([
        _att("commercial registration", cr_number="1010123456"),
        _att("zakat certificate", cr_number="١٠١٠١٢٣٤٥٦"),  # same number, Arabic-Indic
    ])
    out = CHECKS["attachment_identity_consistent"](claim, {})
    assert out.ok is True


def test_identity_mismatch_fails_and_names_both_documents():
    claim = _claim([
        _att("commercial registration", cr_number="1010123456"),
        _att("gosi certificate", cr_number="1010999999"),
    ])
    out = CHECKS["attachment_identity_consistent"](claim, {})
    assert out.ok is False
    assert "1010123456" in out.detail_en and "1010999999" in out.detail_en


def test_identity_single_document_skips():
    claim = _claim([_att("commercial registration", cr_number="1010123456")])
    assert CHECKS["attachment_identity_consistent"](claim, {}).ok is None


# ── VAT number vs the invoice ──────────────────────────────────────────────


def test_vat_matches_invoice_ok():
    inv = InvoiceDoc(invoice_no="INV-1", seller_vat_number="310122393500003")
    claim = _claim([_att("zakat certificate", vat_number="310122393500003")], invoice=inv)
    assert CHECKS["attachment_vat_matches_invoice"](claim, {}).ok is True


def test_vat_differs_from_invoice_fails():
    inv = InvoiceDoc(invoice_no="INV-1", seller_vat_number="310122393500003")
    claim = _claim([_att("zakat certificate", vat_number="311111111100003")], invoice=inv)
    out = CHECKS["attachment_vat_matches_invoice"](claim, {})
    assert out.ok is False


def test_vat_check_skips_without_invoice():
    claim = _claim([_att("zakat certificate", vat_number="310122393500003")])
    assert CHECKS["attachment_vat_matches_invoice"](claim, {}).ok is None


# ── vendor name consistency ────────────────────────────────────────────────


def test_vendor_name_suffix_variant_counts_as_agreement():
    claim = _claim(
        [_att("commercial registration", vendor_name_ar="شركة النخيل للمقاولات المحدودة")],
        vendor_name_ar="شركة النخيل للمقاولات",
    )
    assert CHECKS["attachment_vendor_name_consistent"](claim, {}).ok is True


def test_vendor_name_different_entity_flags():
    claim = _claim(
        [_att("commercial registration", vendor_name_ar="مؤسسة الصقر الذهبي للتجارة")],
        vendor_name_ar="شركة النخيل للمقاولات",
    )
    out = CHECKS["attachment_vendor_name_consistent"](claim, {})
    assert out.ok is False


def test_vendor_name_single_source_skips():
    claim = _claim([_att("boq")], vendor_name_ar="شركة النخيل للمقاولات")
    assert CHECKS["attachment_vendor_name_consistent"](claim, {}).ok is None


# ── identifier format plausibility (misread tripwire) ──────────────────────


def test_id_formats_ok_for_official_shapes():
    claim = _claim([
        _att("commercial registration", cr_number="١٠١٠١٢٣٤٥٦"),
        _att("zakat certificate", vat_number="310122393500003"),
    ])
    assert CHECKS["attachment_id_formats"](claim, {}).ok is True


def test_id_formats_flags_dropped_digit():
    claim = _claim([_att("commercial registration", cr_number="101012345")])  # 9 digits
    out = CHECKS["attachment_id_formats"](claim, {})
    assert out.ok is False
    assert "101012345" in out.detail_en


def test_id_formats_flags_bad_vat():
    claim = _claim([_att("zakat certificate", vat_number="1234567890")])
    assert CHECKS["attachment_id_formats"](claim, {}).ok is False


# ── certificate validity at the claim date ─────────────────────────────────


def test_expired_zakat_certificate_fails():
    claim = _claim([_att("zakat certificate", expiry_date="2026-01-31")], claim_date="2026-06-01")
    out = CHECKS["attachment_certificates_valid"](claim, {})
    assert out.ok is False
    assert "2026-01-31" in out.detail_en


def test_valid_certificates_pass():
    claim = _claim(
        [
            _att("zakat certificate", expiry_date="2026-12-31"),
            _att("gosi certificate", expiry_date="2027-01-15"),
        ],
        claim_date="2026-06-01",
    )
    assert CHECKS["attachment_certificates_valid"](claim, {}).ok is True


def test_the_newest_certificate_of_a_kind_is_the_one_judged():
    """A vendor files this year's zakat certificate beside last year's:
    the newest (by issue date, expiry as the proxy) is judged, the older
    copy is listed as superseded in the evidence — not as expired."""
    from app.domain.models import DetectedAttachment

    old = DetectedAttachment(file_name="zakat-2025.pdf", doc_key="zakat certificate", fields={"issue_date": "2025-04-20", "expiry_date": "2026-04-30"})
    new = DetectedAttachment(file_name="zakat-2026.pdf", doc_key="zakat certificate", fields={"issue_date": "2026-04-22", "expiry_date": "2027-04-30"})
    claim = _claim([old, new, _att("gosi certificate", expiry_date="2026-12-01")], claim_date="2026-06-01")
    out = CHECKS["attachment_certificates_valid"](claim, {})
    assert out.ok is True, out.detail_en
    assert [e["file"] for e in out.evidence["vendor_file"]] == ["zakat-2026.pdf", "gosi certificate.pdf"]
    assert out.evidence["superseded"] == [{"document": "zakat certificate", "file": "zakat-2025.pdf", "page": 0, "dated": "2025-04-20", "expiry_date": "2026-04-30"}]
    assert "superseded" in out.detail_en
    # the order the files were picked in does not matter
    assert CHECKS["attachment_certificates_valid"](_claim([new, old], claim_date="2026-06-01"), {}).ok is True

    # no issue date printed: the later expiry is the newer certificate
    old2 = DetectedAttachment(file_name="gosi-a.pdf", doc_key="gosi certificate", fields={"expiry_date": "2026-03-01"})
    new2 = DetectedAttachment(file_name="gosi-b.pdf", doc_key="gosi certificate", fields={"expiry_date": "2026-09-01"})
    assert CHECKS["attachment_certificates_valid"](_claim([old2, new2], claim_date="2026-06-01"), {}).ok is True

    # the newest copy itself expired: still a failure, older copy still superseded
    claim = _claim([old, new], claim_date="2027-06-01")
    out = CHECKS["attachment_certificates_valid"](claim, {})
    assert out.ok is False and "2027-04-30" in out.detail_en and "2026-04-30" not in out.detail_en.split("superseded")[0]


def test_a_2025_format_cr_beside_the_old_regional_one_is_the_current_one():
    """The new one-page CR prints an issue date and no expiry; the old
    regional certificate beside it prints an expiry that has passed. The
    new one is the current certificate (nothing to compare — no expiry),
    the old one is superseded, and the package is not failed on it."""
    from app.domain.models import DetectedAttachment

    old = DetectedAttachment(file_name="cr-old.pdf", doc_key="commercial registration", fields={"cr_number": "1010829113", "issue_date": "2021-05-10", "expiry_date": "2025-05-09"})
    new = DetectedAttachment(file_name="cr-new.pdf", doc_key="commercial registration", fields={"unified_number": "7030999093", "issue_date": "2025-06-01"})
    out = CHECKS["attachment_certificates_valid"](_claim([old, new], claim_date="2026-06-01"), {})
    assert out.ok is True, out.detail_en  # the 2025-format certificate is current as filed
    assert [e["file"] for e in out.evidence["vendor_file"]] == ["cr-new.pdf"]

    # with a dated zakat certificate beside them the check runs, and the old CR is not "expired"
    out = CHECKS["attachment_certificates_valid"](_claim([old, new, _att("zakat certificate", expiry_date="2026-12-31")], claim_date="2026-06-01"), {})
    assert out.ok is True, out.detail_en
    assert [e["file"] for e in out.evidence["superseded"]] == ["cr-old.pdf"]


def test_a_2025_format_cr_is_current_on_its_own():
    """The one-page certificate under the 2025 Commercial Register Law
    prints the unified number and no expiry — the register no longer
    expires. Alone in the file it passes as a valid certificate, plainly;
    an old-format certificate with no readable expiry stays uncompared."""
    from app.domain.models import DetectedAttachment

    new = DetectedAttachment(file_name="cr-new.pdf", doc_key="commercial registration", page=1, fields={"unified_number": "7030999093", "issue_date": "2025-06-01"})
    out = CHECKS["attachment_certificates_valid"](_claim([new], claim_date="2026-06-01"), {})
    assert out.ok is True
    assert out.detail_en == "All certificates valid as of 2026-06-01."
    assert out.evidence["vendor_file"] == [{"document": "commercial registration", "file": "cr-new.pdf", "page": 1, "unified_number": "7030999093", "issue_date": "2025-06-01"}]

    legacy = DetectedAttachment(file_name="cr-old.pdf", doc_key="commercial registration", fields={"cr_number": "1010829113"})
    assert CHECKS["attachment_certificates_valid"](_claim([legacy], claim_date="2026-06-01"), {}).ok is None


def test_hijri_printed_expiry_is_left_to_the_human_eye():
    claim = _claim([_att("zakat certificate", expiry_date="1447-11-20")], claim_date="2026-06-01")
    assert CHECKS["attachment_certificates_valid"](claim, {}).ok is None


# ── gate behaviour: ERP claims without detections are untouched ────────────


def test_prefinance_gate_skips_cross_checks_without_detections():
    claim = _claim([])
    claim.documents.attachments = [
        "contract", "boq", "award letter", "work commencement",
        "commercial registration", "zakat certificate", "gosi certificate",
    ]
    run = run_rulepack("prefinance", "prefinance.yaml", claim)
    new_rules = {
        "prefinance.identity_consistent", "prefinance.vat_matches_invoice",
        "prefinance.vendor_name_consistent", "prefinance.identifier_format",
        "prefinance.certificates_valid",
    }
    assert not new_rules & {f.rule_id for f in run.findings}


def test_prefinance_gate_surfaces_identity_mismatch():
    inv = InvoiceDoc(invoice_no="INV-1", seller_vat_number="310122393500003")
    claim = _claim(
        [
            _att("commercial registration", cr_number="1010123456", vat_number="310122393500003"),
            _att("zakat certificate", cr_number="1010999999", vat_number="310122393500003"),
        ],
        invoice=inv,
    )
    run = run_rulepack("prefinance", "prefinance.yaml", claim)
    by_rule = {f.rule_id: f for f in run.findings}
    assert by_rule["prefinance.identity_consistent"].severity is Severity.fail
    assert by_rule["prefinance.vat_matches_invoice"].severity is Severity.ok


# ── text-layer witness on the extracted identity fields ────────────────────

_PAGE_TEXT = (
    "شهادة رقم 78901\n"
    "السجل التجاري: ١٠١٠١٢٣٤٥٦\n"
    "الرقم الضريبي 310122393500003\n"
    "صالحة حتى 2026-12-31\n"
)


def test_witness_fixes_transposed_cr_digits():
    fields = {"cr_number": "1010123465", "vat_number": "310122393500003"}  # last two CR digits swapped
    out = witness_identity_fields(fields, _PAGE_TEXT)
    assert out["cr_number"] == "1010123456"
    assert out["vat_number"] == "310122393500003"


def test_witness_leaves_confirmed_values_alone():
    fields = {"cr_number": "1010123456", "reference_no": "78901"}
    assert witness_identity_fields(fields, _PAGE_TEXT) == fields


def test_witness_does_nothing_without_text_layer():
    fields = {"cr_number": "1010123465"}
    assert witness_identity_fields(fields, "") == fields


_CERT_TEXT = (
    "شهادة تسجيل مجموعة ضريبية في ضريبة القيمة المضافة\n"
    "الرقم الضريبي: ٣٠٠٠٩٢٤٧٨٥١٠٠٠٣ . مرفق بيان بأعضاء المجموعة الضريبية.\n"
    "100200000418627\n"
    "الهاتف: ٠٠٩٦٦٥٠١٢٣٤٥٦٧\n"
)


def test_witness_settles_two_wrong_digits_in_a_vat_number():
    # VRM-900005: the reader returned ٨٥١ as ١٨١ inside the group's VAT number;
    # the certificate's text layer prints it exactly.
    fields = {"vat_number": "300092471810003", "reference_no": "100200000418627"}
    out = witness_identity_fields(fields, _CERT_TEXT)
    assert out["vat_number"] == "300092478510003"
    assert out["reference_no"] == "100200000418627"


def test_witness_settles_two_wrong_digits_in_a_cr_number():
    # VRM-900001 zakat certificate: ٢ and ٣ came back as ٧ in the CR number.
    text = "الرقم المميز ٣١١٠٠٤٤٢٩٦\nرقم الشهادة ١٠٢٦١١٨٨٤٥\nرقم هوية ٧٠٠١١٨٨٢٤٥\nسجل تجاري / رخصة / عقد رقم ١٠١٠٢٠٤٦٣١\n"
    out = witness_identity_fields({"cr_number": "١٠١٠٧٠٤٦٧١", "reference_no": "1026118845"}, text)
    assert out["cr_number"] == "1010204631"
    assert out["reference_no"] == "1026118845"


# ── findings name the document they read ───────────────────────────────────


def test_findings_name_the_file_and_page_of_each_document():
    inv = InvoiceDoc(invoice_no="INV-1", seller_vat_number="300092478510003")
    bundle = DetectedAttachment(file_name="شهادات الواحة222.pdf", doc_key="other", page=2, fields={"vat_number": "300092471810003"})
    coc_print = DetectedAttachment(file_name="طباعة (1).pdf", doc_key="other", page=1, fields={"vat_number": "300092478510003"})
    claim = _claim([coc_print, bundle], invoice=inv)
    out = CHECKS["attachment_vat_matches_invoice"](claim, {})
    assert out.ok is False
    assert "شهادات الواحة222.pdf p. 2: 300092471810003" in out.detail_en
    assert "شهادات الواحة222.pdf ص 2" in out.detail_ar
    assert "other" not in out.detail_en
    rows = out.evidence["vendor_file"]
    assert [r["file"] for r in rows] == ["طباعة (1).pdf", "شهادات الواحة222.pdf"]  # two "other" documents, both kept
    assert rows[1] == {"document": "other", "file": "شهادات الواحة222.pdf", "page": 2, "vat_number": "300092471810003"}
    ident = CHECKS["attachment_identity_consistent"](claim, {})
    assert ident.ok is False
    assert len(ident.evidence["vendor_file"]) == 2


def test_malformed_identifier_never_accuses_a_second_establishment():
    # VRM-900001: a postal code filed as the award letter's CR number must not
    # turn "one vendor identity" red — only the format warning points at it.
    cr = DetectedAttachment(file_name="cr.pdf", doc_key="commercial registration", page=2, fields={"cr_number": "1010204631"})
    zakat = DetectedAttachment(file_name="zakat.pdf", doc_key="zakat certificate", page=1, fields={"cr_number": "1010204631"})
    award = DetectedAttachment(file_name="award.pdf", doc_key="award letter", page=1, fields={"cr_number": "11437"})
    claim = _claim([award, cr, zakat])
    ident = CHECKS["attachment_identity_consistent"](claim, {})
    assert ident.ok is True
    assert [r["file"] for r in ident.evidence["vendor_file"]] == ["cr.pdf", "zakat.pdf"]
    fmt = CHECKS["attachment_id_formats"](claim, {})
    assert fmt.ok is False
    assert "award.pdf p. 1: CR number '11437'" in fmt.detail_en


def test_cr_certificate_without_a_readable_cr_warns():
    cr = DetectedAttachment(file_name="cr.pdf", doc_key="commercial registration", page=1, fields={"vendor_name_ar": "شركة"})
    out = CHECKS["attachment_id_formats"](_claim([cr]), {})
    assert out.ok is False
    assert "Commercial registration — cr.pdf p. 1: no CR or unified national number could be read" in out.detail_en
    assert CHECKS["attachment_identity_consistent"](_claim([cr]), {}).ok is None


def test_new_cr_certificate_links_to_the_zakat_certificate_through_the_unified_number():
    # VRM-900002: the 2026 CR certificate prints only the unified national
    # number; the zakat certificate prints it beside the legacy CR.
    cr = DetectedAttachment(file_name="cr.pdf", doc_key="commercial registration", page=1, fields={"unified_number": "7003145926"})
    zakat = DetectedAttachment(
        file_name="zakat.pdf", doc_key="zakat certificate", page=1, fields={"cr_number": "1010388120", "unified_number": "٧٠٠٣١٤٥٩٢٦"}
    )
    claim = _claim([cr, zakat])
    assert CHECKS["attachment_identity_consistent"](claim, {}).ok is True
    assert CHECKS["attachment_id_formats"](claim, {}).ok is True
    # a different unified number IS a different establishment
    other = DetectedAttachment(file_name="gosi.pdf", doc_key="gosi certificate", page=1, fields={"unified_number": "7009999999"})
    out = CHECKS["attachment_identity_consistent"](_claim([cr, zakat, other]), {})
    assert out.ok is False and "7009999999" in out.detail_en and "Unified national number" in out.detail_en


# ── the witness covers every compared field, and says what it found ────────

_LETTER_TEXT = (
    "خطاب ترسية رقم 25218643\n"
    "التاريخ 19/09/2024\n"
    "المنافسة RFQ24/117\n"
    "القيمة 8,050,000.00 ريال شامل الضريبة\n"
    "صالحة حتى 2026-12-31\n"
)


def test_witness_reports_a_status_per_compared_field():
    from app.services.extraction.attachments import witness_fields

    fields = {"reference_no": "25128643", "contract_no": "RFQ24/117", "contract_value_with_vat": "8,500,000.00", "issue_date": "2024-09-19", "term_months": "18", "vendor_name_ar": "شركة"}
    out, status = witness_fields(fields, _LETTER_TEXT)
    assert out["reference_no"] == "25218643" and out["contract_value_with_vat"] == "8050000.00"
    assert status == {"reference_no": "corrected", "contract_no": "printed", "contract_value_with_vat": "corrected", "issue_date": "printed"}
    # no text: nothing changes, every compared field is unconfirmed, the rest unmentioned
    out, status = witness_fields(fields, "")
    assert out == fields and status == {k: "unconfirmed" for k in ("reference_no", "contract_no", "contract_value_with_vat", "issue_date")}


def test_witness_settles_a_date_only_toward_the_one_printed_date_a_slip_away():
    from app.services.extraction.attachments import witness_fields

    # year misread on an expiry the page prints (day-first) — corrected
    out, status = witness_fields({"expiry_date": "2025-12-31"}, "شهادة رقم 1026118845\nصالحة حتى 31/12/2026\nصدرت 01/01/2026")
    assert out["expiry_date"] == "2026-12-31" and status["expiry_date"] == "corrected"
    # the printed date in either order counts as printed — order is settled elsewhere
    assert witness_fields({"expiry_date": "2026-03-01"}, "01/03/2026 0000 1111 2222")[1] == {"expiry_date": "printed"}
    # one printed date a slip away, the other two slips: the near one wins
    out, status = witness_fields({"expiry_date": "2026-06-21"}, "من 2025-06-20 إلى 2026-06-20 . 1234 5678")
    assert out["expiry_date"] == "2026-06-20" and status["expiry_date"] == "corrected"
    # two printed dates each one slip away: ambiguous, left alone
    out, status = witness_fields({"expiry_date": "2026-06-22"}, "من 2026-06-20 إلى 2026-06-25 . 1234 5678")
    assert out["expiry_date"] == "2026-06-22" and status["expiry_date"] == "unconfirmed"
    # Hijri prints are never a witness and never corrected
    assert witness_fields({"expiry_date": "1447-11-20"}, "1447/11/21 1447/11/20 1000 2000")[1] == {"expiry_date": "unconfirmed"}


def test_identity_one_slip_apart_on_an_unconfirmed_page_is_a_reading_to_check():
    slipped = _att("gosi certificate", cr_number="1010123465")  # last two digits swapped, nothing witnessed it
    claim = _claim([_att("commercial registration", cr_number="1010123456", ) , slipped])
    claim.documents.detected_attachments[0].witness = {"cr_number": "printed"}
    out = CHECKS["attachment_identity_consistent"](claim, {})
    assert out.ok is False and out.severity_override is Severity.warn and "one digit apart" in out.detail_en
    # both pages print their numbers: two establishments, the accusation stands
    slipped.witness = {"cr_number": "printed"}
    out = CHECKS["attachment_identity_consistent"](claim, {})
    assert out.ok is False and out.severity_override is None
    # far apart: never softened
    slipped.fields["cr_number"], slipped.witness = "1010999999", {}
    assert CHECKS["attachment_identity_consistent"](claim, {}).severity_override is None


def test_expired_certificate_whose_date_no_page_confirmed_warns_instead_of_failing():
    cert = _att("zakat certificate", expiry_date="2026-01-31")
    claim = _claim([cert], claim_date="2026-06-01")
    out = CHECKS["attachment_certificates_valid"](claim, {})
    assert out.ok is False and out.severity_override is Severity.warn and "could not be confirmed" in out.detail_en
    cert.witness = {"expiry_date": "printed"}
    out = CHECKS["attachment_certificates_valid"](claim, {})
    assert out.ok is False and out.severity_override is None and "could not be confirmed" not in out.detail_en


def test_identified_document_label_carries_its_type_and_file():
    det = DetectedAttachment(file_name="zakat.pdf", doc_key="zakat certificate", page=1, fields={"expiry_date": "2026-04-30"})
    out = CHECKS["attachment_certificates_valid"](_claim([det], claim_date="2026-06-01"), {})
    assert out.ok is False
    assert "Zakat certificate — zakat.pdf p. 1 expired 2026-04-30" in out.detail_en
    assert out.evidence["vendor_file"] == [{"document": "zakat certificate", "file": "zakat.pdf", "page": 1, "expiry_date": "2026-04-30"}]


def test_a_run_refiles_detections_stored_by_an_older_reader():
    """A claim whose CR certificate was identified before the format filing
    carries the 2025-format number as cr_number on its record; the run
    settles the slot before the rules see it, so the format rule passes and
    the identity cross-check compares it with the zakat certificate's
    unified number instead of nothing."""
    from app.domain.models import Claim, ClaimDocuments, DetectedAttachment
    from app.services.pipeline import run_claim

    claim = Claim(
        id="VRM-T-REFILE", po_no="PO1", contract_value=100.0, origin="submitted",
        documents=ClaimDocuments(detected_attachments=[
            DetectedAttachment(file_name="cr.pdf", doc_key="commercial registration", page=1, fields={"cr_number": "7030999093"}),
            DetectedAttachment(file_name="zakat.pdf", doc_key="zakat certificate", page=1, fields={"cr_number": "1010829113", "unified_number": "7030999093"}),
        ]),
    )
    result = run_claim(claim, {"prefinance"})
    findings = {f.rule_id: f for g in result.gates for f in g.findings}
    assert findings["prefinance.identifier_format"].severity.value == "ok", findings["prefinance.identifier_format"].detail_en
    assert findings["prefinance.identity_consistent"].severity.value == "ok", findings["prefinance.identity_consistent"].detail_en
    cr = next(a for a in result.extracted.detected_attachments if a.doc_key == "commercial registration")
    assert cr.fields == {"unified_number": "7030999093"}


def test_an_expired_certificate_holds_the_claim_for_review_instead_of_rejecting():
    """Zakat certificates renew every April for every December-year-end
    vendor; an expired one is a document to request, not a claim defect —
    the gate grades it warn (needs a human), never fail (reject)."""
    from app.domain.models import Severity

    claim = _claim([_att("zakat certificate", expiry_date="2026-01-31")], claim_date="2026-06-01")
    run = run_rulepack("prefinance", "prefinance.yaml", claim)
    finding = next(f for f in run.findings if f.rule_id == "prefinance.certificates_valid")
    assert finding.severity is Severity.warn
    assert "2026-01-31" in finding.detail_en
