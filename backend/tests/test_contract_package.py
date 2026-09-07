"""The contract package: the award letter and the commencement minutes are
filed WITH the contract (step 2), where the end date is confirmed — not with
the vendor file at step 5. Modelled on a client claim (every number synthetic):
the minutes declare the works started 2025/1/1 and cite award letter
2410557 and project RFQ24/117 for 8,050,000.00; the letter awards tender
RFQ24/117 for the same amount over 18 months."""

from app.domain.models import CocDoc, ContractDoc, ContractTerm, DetectedAttachment, Severity
from app.services.datasource import get_source
from app.services.pipeline import run_claim
from app.services.rules.engine import CHECKS

LETTER = DetectedAttachment(
    file_name="award.pdf", doc_key="award letter", page=1,
    fields={"reference_no": "2410557", "issue_date": "2024-09-19", "contract_no": "RFQ24/117", "contract_value_with_vat": "8050000.00", "term_months": "18"},
)
MINUTES = DetectedAttachment(
    file_name="minutes.pdf", doc_key="work commencement", page=1,
    fields={"issue_date": "2025-01-01", "commencement_date": "2025-01-01", "award_letter_no": "2410557", "contract_no": "P RFQ24/117", "contract_value_with_vat": "8,050,000.00"},
)
CONTRACT = ContractDoc(contract_no="RFQ24/117", value_with_vat=8050000.00, term=ContractTerm(months=18, runs_from="commencement", ref="5", page=7), page=2, source_file="contract.pdf")


def _claim(*dets: DetectedAttachment, contract: ContractDoc | None = CONTRACT):
    claim = get_source().get_claim("VRM-002401").model_copy(deep=True)
    claim.documents.contract = contract
    claim.documents.detected_attachments = list(dets)
    return claim


def _gate(claim, gate_id):
    result = run_claim(claim)
    gate = next(g for g in result.gates if g.gate == gate_id)
    return {f.rule_id: f for f in gate.findings}


def test_package_matching_the_contract_passes_and_cites_both_documents():
    out = CHECKS["contract_package_consistent"](_claim(LETTER, MINUTES), {})
    assert out.ok is True
    assert "match the contract" in out.detail_en
    assert out.evidence["contract"] == {"contract_no": "RFQ24/117", "contract_value_with_vat": 8050000.00, "term_months": 18}
    rows = out.evidence["vendor_file"]
    assert [r["document"] for r in rows] == ["award letter", "work commencement"]
    assert rows[0]["file"] == "award.pdf" and rows[0]["contract_no"] == "RFQ24/117" and rows[0]["term_months"] == "18"
    assert rows[1]["commencement_date"] == "2025-01-01" and rows[1]["award_letter_no"] == "2410557"
    # a step-2 finding, silent when neither document is filed
    assert _gate(_claim(LETTER, MINUTES), "boq_match")["boq.contract_package"].severity is Severity.ok
    assert "boq.contract_package" not in _gate(_claim(), "boq_match")


def test_wrong_contract_wrong_amount_wrong_term_and_uncited_letter_each_fail():
    other = LETTER.model_copy(update={"fields": {**LETTER.fields, "contract_no": "RFQ24/224"}})
    out = CHECKS["contract_package_consistent"](_claim(other, MINUTES), {})
    assert out.ok is False and "awards tender RFQ24/224, not RFQ24/117" in out.detail_en
    dearer = MINUTES.model_copy(update={"fields": {**MINUTES.fields, "contract_value_with_vat": "8,600,000.00"}})
    out = CHECKS["contract_package_consistent"](_claim(LETTER, dearer), {})
    assert out.ok is False and "states 8,600,000.00 incl. VAT; the contract's value is 8,050,000.00" in out.detail_en
    longer = LETTER.model_copy(update={"fields": {**LETTER.fields, "term_months": "24"}})
    out = CHECKS["contract_package_consistent"](_claim(longer, MINUTES), {})
    assert out.ok is False and "term of 24 months; the contract's clause says 18" in out.detail_en
    another = MINUTES.model_copy(update={"fields": {**MINUTES.fields, "award_letter_no": "2410999"}})
    out = CHECKS["contract_package_consistent"](_claim(LETTER, another), {})
    assert out.ok is False and "cite award letter 2410999; the filed letter is 2410557" in out.detail_en


def test_package_without_a_contract_read_falls_back_to_the_header_and_skips_what_it_cannot_compare():
    claim = _claim(LETTER, contract=None)
    claim.po_no = "RFQ24/117"
    claim.contract_value = 7000000.0  # 8,050,000.00 / 1.15
    out = CHECKS["contract_package_consistent"](claim, {})
    assert out.ok is True and out.evidence["contract"] == {"contract_no": "RFQ24/117", "contract_value_with_vat": 8050000.0}
    assert out.detail_en == "The Award letter matches the contract on every value it prints (number, value, term)."
    # nothing comparable printed: no verdict
    bare = DetectedAttachment(file_name="award.pdf", doc_key="award letter", fields={"reference_no": "2410557"})
    claim = _claim(bare, contract=None)
    claim.po_no, claim.contract_value = "", 0.0
    assert CHECKS["contract_package_consistent"](claim, {}).ok is None


def test_coc_start_date_is_checked_against_the_minutes():
    claim = _claim(MINUTES)
    claim.documents.coc = CocDoc(coc_no="COC-1", coc_date="2026-07-06", claim_amount=claim.claim_amount_total, site_handover_date="2025-01-01")
    out = CHECKS["coc_site_handover_matches_minutes"](claim, {})
    assert out.ok is True and out.evidence["coc_site_handover_date"] == "2025-01-01"
    assert out.evidence["vendor_file"] == [{"document": "work commencement", "file": "minutes.pdf", "page": 1, "commencement_date": "2025-01-01"}]
    claim.documents.coc.site_handover_date = "2025-02-01"
    out = CHECKS["coc_site_handover_matches_minutes"](claim, {})
    assert out.ok is False and "started 2025-02-01; the commencement minutes say 2025-01-01 (31 day(s) apart)" in out.detail_en
    # a step-3 finding; no minutes -> no verdict
    assert _gate(claim, "three_way_match")["three_way.coc_site_handover"].severity is Severity.warn
    claim.documents.detected_attachments = []
    assert CHECKS["coc_site_handover_matches_minutes"](claim, {}).ok is None


def test_coc_start_date_read_in_the_other_day_month_order_still_matches():
    """D365 prints month-first: 03/01/2025 (1 March) is read as 3 January.
    Once the COC's own contract-end anchor pins the order, the start date is
    swapped the same way."""
    minutes = MINUTES.model_copy(update={"fields": {**MINUTES.fields, "commencement_date": "2025-03-01"}})
    claim = _claim(minutes)
    claim.contract_end_date = "2026-07-01"
    claim.documents.coc = CocDoc(coc_no="COC-1", coc_date="2026-06-07", claim_amount=claim.claim_amount_total, contract_end_date="2026-01-07", site_handover_date="2025-01-03")
    out = CHECKS["coc_site_handover_matches_minutes"](claim, {})
    assert out.ok is True and out.evidence["coc_site_handover_date"] == "2025-03-01"
