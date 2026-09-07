"""A contract end date no document prints: the term clause added to the
dated event it runs from — arithmetic recorded on the contract and cited by
every rule that uses the date.

Fielded 2026-09-07 (VRM-900004): the final check reported 5 days of delay
against "contract end 2026-07-01", a date the reviewer could not find on any
page. The contract sets its term as [18] months from the commencement notice
(clause 5, p. 7); the minutes are dated 2025-01-01; the model had added them
and reported only the sum. The sum now comes with its working."""

from datetime import date

from app.domain.models import (
    ClaimDocuments,
    CocDoc,
    ContractDoc,
    ContractKind,
    ContractTerm,
    DetectedAttachment,
    EndDateDerivation,
    PenaltyTerm,
    Severity,
)
from app.services.datasource import get_source
from app.services.extraction import reconcile as rc
from app.services.extraction.gpt_extractor import attachment_anchors
from app.services.pipeline import run_claim

MINUTES = {"date": "2025-01-01", "page": 1, "source_file": "minutes.pdf", "document": "work commencement"}
COC_HANDOVER = {"date": "2025-01-01", "page": 1, "source_file": "coc.pdf", "document": "coc"}
SIGNING = {"date": "2024-11-11", "page": 2, "source_file": "contract.pdf", "document": "contract_boq"}
TERM = ContractTerm(
    text_ar="يتعهد المتعاقد بتنفيذ وإتمام جميع الخدمات خلال مدة [18] شهر ميلادي من تاريخ إشعار البدء بالعمل بعد توقيع العقد",
    months=18,
    runs_from="commencement",
    ref="5",
    page=7,
    source_file="contract.pdf",
)


def _docs(term: ContractTerm | None, end_date: str = "") -> ClaimDocuments:
    return ClaimDocuments(contract=ContractDoc(contract_no="RFQ24/117", start_date="2024-11-11", end_date=end_date, term=term, page=2, source_file="contract.pdf"))


def test_add_period_counts_calendar_months_and_clamps_the_day():
    assert rc._add_period(date(2025, 1, 1), 18, 0) == date(2026, 7, 1)
    assert rc._add_period(date(2025, 1, 31), 1, 0) == date(2025, 2, 28)
    assert rc._add_period(date(2025, 11, 15), 3, 10) == date(2026, 2, 25)
    assert rc._add_period(date(2025, 1, 1), 0, 45) == date(2025, 2, 15)


def test_derive_end_date_adds_the_term_to_the_commencement_date_and_records_it():
    docs = _docs(TERM)
    assert rc.derive_end_date(docs, {"commencement_date": MINUTES})
    assert docs.contract.end_date == "2026-07-01"
    assert docs.contract.end_date_derived == EndDateDerivation(
        anchor="commencement_date", anchor_date="2025-01-01", anchor_document="work commencement",
        anchor_file="minutes.pdf", anchor_page=1, months=18, days=0, by="term",
    )


def test_derive_end_date_falls_back_to_the_site_handover_and_never_to_signing():
    docs = _docs(TERM)
    assert rc.derive_end_date(docs, {"site_handover_date": COC_HANDOVER, "signing_date": SIGNING})
    assert docs.contract.end_date == "2026-07-01"
    assert docs.contract.end_date_derived.anchor == "site_handover_date"
    assert docs.contract.end_date_derived.anchor_document == "coc"
    # only the signing date on file: a term from the commencement notice cannot run from it
    docs = _docs(TERM)
    assert not rc.derive_end_date(docs, {"signing_date": SIGNING})
    assert docs.contract.end_date == "" and docs.contract.end_date_derived is None
    # a term from signing does
    docs = _docs(ContractTerm(months=12, runs_from="signing"))
    assert rc.derive_end_date(docs, {"signing_date": SIGNING, "commencement_date": MINUTES})
    assert docs.contract.end_date == "2025-11-11" and docs.contract.end_date_derived.anchor == "signing_date"
    # a clause that names no event runs from the works' start
    docs = _docs(ContractTerm(months=6))
    assert rc.derive_end_date(docs, {"signing_date": SIGNING, "commencement_date": MINUTES})
    assert docs.contract.end_date == "2025-07-01" and docs.contract.end_date_derived.anchor == "commencement_date"


def test_derive_end_date_never_touches_a_printed_end_date_or_an_unquantified_term():
    docs = _docs(TERM, end_date="2026-06-30")
    assert not rc.derive_end_date(docs, {"commencement_date": MINUTES})
    assert docs.contract.end_date == "2026-06-30" and docs.contract.end_date_derived is None
    docs = _docs(ContractTerm(text_ar="مدة العقد حسب الجدول الزمني المعتمد"))
    assert not rc.derive_end_date(docs, {"commencement_date": MINUTES})
    assert docs.contract.end_date == ""
    # bare-string anchors (an older cache) still add up — without a file to cite
    docs = _docs(TERM)
    assert rc.derive_end_date(docs, {"commencement_date": "2025-01-01"})
    assert docs.contract.end_date == "2026-07-01" and docs.contract.end_date_derived.anchor_file == ""
    # a term left as a bare phrase in end_date is the reconcile model's job, not arithmetic's
    docs = _docs(TERM, end_date="18 شهراً من تاريخ إشعار البدء")
    assert rc.derive_end_date(docs, {"commencement_date": MINUTES})  # non-ISO end date: the term still wins
    assert docs.contract.end_date == "2026-07-01"


def test_attachment_anchors_put_the_commencement_minutes_first():
    claim = get_source().get_claim("VRM-002401").model_copy(deep=True)
    claim.documents.detected_attachments = [
        DetectedAttachment(file_name="محضر بدء الاعمال.pdf", doc_key="work commencement", fields={"vendor_name_ar": "x", "issue_date": "2025-01-01"}, page=1),
        DetectedAttachment(file_name="cr.pdf", doc_key="commercial registration", fields={"issue_date": "2024-01-01"}, page=1),
    ]
    reads = {"commencement_date": {**COC_HANDOVER, "date": "2025-01-05"}, "site_handover_date": COC_HANDOVER}
    out = attachment_anchors(claim, reads)
    assert out["commencement_date"] == {"date": "2025-01-01", "page": 1, "source_file": "محضر بدء الاعمال.pdf", "document": "work commencement"}
    assert out["site_handover_date"] is COC_HANDOVER
    assert set(out) == {"commencement_date", "site_handover_date"}  # the CR's date is no anchor


# ------------------------------------------------------------------ the rules


def _gate(claim, gate_id):
    result = run_claim(claim)
    gate = next(g for g in result.gates if g.gate == gate_id)
    return {f.rule_id: f for f in gate.findings}


def _derived_claim():
    claim = get_source().get_claim("VRM-002401").model_copy(deep=True)
    claim.contract_kind = ContractKind.works
    claim.contract_end_date = ""
    claim.documents.contract = ContractDoc(
        contract_no="RFQ24/117",
        start_date="2024-11-11",
        end_date="2026-07-01",
        term=TERM,
        page=2,
        source_file="contract.pdf",
        penalty_terms=[PenaltyTerm(kind="delay", cap_percent=20.0, text_ar="لا يتجاوز إجمالي الغرامة 20%", ref="4.1", page=27, source_file="contract.pdf")],
        end_date_derived=EndDateDerivation(anchor="commencement_date", anchor_date="2025-01-01", anchor_document="work commencement", anchor_file="minutes.pdf", anchor_page=1, months=18),
    )
    claim.documents.coc = CocDoc(
        coc_no="COC-1", coc_date="2026-07-06", claim_amount=claim.claim_amount_total, contract_end_date="2026-07-01",
        has_delay=True, has_stoppage=False, has_observations=True, delay_days=20,
    )
    claim.documents.penalties = []
    return claim


def test_delay_finding_cites_the_clause_and_the_minutes_behind_a_computed_end_date():
    claim = _derived_claim()
    by_rule = _gate(claim, "final_check")
    f = by_rule["final.delay_from_dates"]
    assert f.severity is Severity.warn and f.evidence["delay_days"] == 5
    assert f.evidence["contract_end"] == "2026-07-01"
    assert f.evidence["coc_delay_days"] == 20  # the COC's own count sits next to the dates' — a 5 vs 20 gap is visible
    rows = f.evidence["contract_end_basis"]
    assert rows[0] == {  # no "days" row: the clause states none, and an empty field is not evidence
        "document": "contract", "file": "contract.pdf", "page": 7,
        "term_months": 18, "runs_from": "commencement", "clause_ref": "5", "clause_text": TERM.text_ar,
    }
    assert rows[1] == {"document": "work commencement", "file": "minutes.pdf", "page": 1, "anchor_event": "commencement_date", "anchor_date": "2025-01-01"}
    assert "Contract end 2026-07-01 is computed: commencement date 2025-01-01 + 18 month(s) per the term clause (clause 5)" in f.detail_en
    assert "نهاية العقد 2026-07-01 محسوبة: تاريخ بدء الأعمال 2025-01-01 + 18 شهراً وفق بند مدة العقد (البند 5)" in f.detail_ar
    # every rule that measures against that date carries the same rows
    assert by_rule["final.penalties_vs_contract"].evidence["contract_end_basis"] == rows
    assert by_rule["final.coc_contract_end"].evidence["contract_end_basis"] == rows


def test_no_basis_rows_when_the_end_date_was_printed_or_typed_differently():
    claim = _derived_claim()
    claim.contract_end_date = "2026-06-30"  # the reviewer's own date rules; the computed one is not what was compared
    f = _gate(claim, "final_check")["final.delay_from_dates"]
    assert f.evidence["delay_days"] == 6 and "contract_end_basis" not in f.evidence and "computed" not in f.detail_en
    claim = _derived_claim()
    claim.contract_end_date = "2026-07-01"  # the reviewer accepted the suggestion: still the computed date, still cited
    assert "contract_end_basis" in _gate(claim, "final_check")["final.delay_from_dates"].evidence
    claim = _derived_claim()
    claim.documents.contract.end_date_derived = None  # printed on the page
    f = _gate(claim, "final_check")["final.delay_from_dates"]
    assert "contract_end_basis" not in f.evidence and "computed" not in f.detail_en
