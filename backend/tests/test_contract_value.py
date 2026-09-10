"""The contract value, three ways the client's documents break the "base
excl. VAT" assumption: the contract prints ONE figure, VAT-inclusive (so the
base is arithmetic, flagged derived); the reader sometimes files that figure
as the base (the printed clause says which side of VAT it is); and D365's
header value IS the VAT-inclusive figure, typed as is (the rules recognise
it against the document instead of treating it as the base)."""

from app.domain.models import Claim, ClaimType, ContractDoc
from app.services.extraction import gpt_vision as gv
from app.services.extraction import text_layer as tl
from app.services.rules import engine

# The article-4 clause as the text layer of the client's contracts yields it
# (glued, ligatures broken) — the figure and the VAT-inclusion wording survive.
ARTICLE_4_INCL = (
    "العقد قيمة 4 ً ريال عةوثالثون وخمسمائةوثمانيةاالفوخمسمائةوأر ثمانيةماليين[ 8,508,534.90 ]يمبلغقدر القيمةاإلجماليةللعقد :أوال "
    "فيذلك بما ،والضرائب كذلككافةالرسوم وتشمل العقد جميعالتكاليفالالزمةلتنفيذ تشمل ،غير ال فقط هللة وتسعون سعودي .املضافة"
)
ARTICLE_4_EXCL = "رقم العقد RFQ24/046 بتاريخ 2024-11-11\nقيمة العقد: مبلغ وقدره ( 7,398,726.00 ) ريال سعودي غير شامل ضريبة القيمة المضافة"


def test_a_lone_vat_inclusive_figure_gets_its_base_derived():
    read = gv.validate_read({"contract": {"contract_no": "RFQ24/046", "value_base": 0, "value_with_vat": 8508534.90, "page": 7}})
    con = read["docs"]["contract"]
    assert con["value_with_vat"] == 8508534.90 and con["value_base"] == 7398726.0 and con["value_base_derived"] is True
    # a printed pair stays as printed, not derived
    read = gv.validate_read({"contract": {"contract_no": "K", "value_base": 20100000.0, "value_with_vat": 23115000.0, "page": 1}})
    con = read["docs"]["contract"]
    assert con["value_base"] == 20100000.0 and con["value_base_derived"] is False
    # the same figure in both fields: base derived (as before), now flagged
    read = gv.validate_read({"contract": {"contract_no": "K", "value_base": 23115000.0, "value_with_vat": 23115000.0, "page": 1}})
    assert read["docs"]["contract"]["value_base"] == 20100000.0 and read["docs"]["contract"]["value_base_derived"] is True


def test_the_clause_says_which_side_of_vat_the_printed_figure_is():
    norm = tl.normalize(ARTICLE_4_INCL)
    assert tl.printed_value_basis(norm, 8508534.90) == "incl"
    assert tl.printed_value_basis(norm, 1234.0) is None  # not printed
    assert tl.printed_value_basis(tl.normalize(ARTICLE_4_EXCL), 7398726.0) == "excl"
    assert tl.printed_value_basis(tl.normalize("قيمة العقد ( 8,508,534.90 ) ريال"), 8508534.90) is None  # silent clause


def test_a_vat_inclusive_figure_filed_as_the_base_is_moved_and_the_base_derived():
    # 2026-09-08: one read in four put the article-4 figure in value_base.
    con = {"contract_no": "RFQ24/046", "value_base": 8508534.90, "value_with_vat": 0.0}
    log = tl.reconcile({"contract": con}, ARTICLE_4_INCL)
    assert con["value_with_vat"] == 8508534.90 and con["value_base"] == 7398726.0 and con["value_base_derived"] is True
    assert any("includes VAT" in line for line in log)
    # the derived base is arithmetic: the witness never "repairs" it against printed near-variants
    con2 = {"contract_no": "RFQ24/046", "value_base": 7398726.0, "value_with_vat": 8508534.90, "value_base_derived": True}
    assert tl.reconcile({"contract": con2}, ARTICLE_4_INCL) == [] and con2["value_base"] == 7398726.0


def test_a_pre_vat_figure_filed_as_the_total_is_moved_back():
    con = {"contract_no": "K", "value_base": 0.0, "value_with_vat": 7398726.0}
    tl.reconcile({"contract": con}, ARTICLE_4_EXCL)
    assert con["value_base"] == 7398726.0 and con["value_with_vat"] == 0.0 and con["value_base_derived"] is False


def _claim(header: float, contract: ContractDoc | None, *, cumulative_prior: float = 6360043.39, claim_base: float = 797790.60) -> Claim:
    claim = Claim(id="VRM-1", origin="submitted", contract_value=header, cumulative_prior=cumulative_prior, claim_amount_base=claim_base,
                  payment_no=11, prior_payment_count=10, claim_type=ClaimType.periodic)
    claim.documents.contract = contract
    return claim


DOC = ContractDoc(contract_no="RFQ24/046", value_base=7398726.0, value_with_vat=8508534.90, value_base_derived=True)


def test_a_vat_inclusive_header_is_recognised_against_the_document():
    # VRM-900005 as typed: the header carries D365's VAT-inclusive 8,508,534.90.
    assert engine.header_base(_claim(8508534.90, DOC)) == (7398726.0, 8508534.90)
    # typed as the base, or without a document to compare with: taken as typed
    assert engine.header_base(_claim(7398726.0, DOC)) == (7398726.0, 0.0)
    assert engine.header_base(_claim(8508534.90, None)) == (8508534.90, 0.0)
    assert engine.header_base(_claim(9000000.0, DOC)) == (9000000.0, 0.0)


def test_the_ceiling_and_its_evidence_use_the_base_when_the_header_is_vat_inclusive():
    out = engine.cumulative_within_contract(_claim(8508534.90, DOC), {})
    assert out.ok is True
    assert out.evidence["contract_value"] == 7398726.0 and out.evidence["header_contract_value_with_vat"] == 8508534.90
    assert out.evidence["remaining"] == round(7398726.0 - (6360043.39 + 797790.60), 2)
    # 15% more claimed than the base allows: caught only because the ceiling is the base, not the header
    out = engine.cumulative_within_contract(_claim(8508534.90, DOC, cumulative_prior=7000000.0, claim_base=797790.60), {})
    assert out.ok is False and "exceeds" in out.detail_en
    # a base header stays exactly as before, evidence unchanged
    out = engine.cumulative_within_contract(_claim(7398726.0, DOC), {})
    assert out.evidence["contract_value"] == 7398726.0 and "header_contract_value_with_vat" not in out.evidence


def test_the_original_with_vat_for_the_coc_check_is_still_the_printed_figure():
    am = engine.amended_contract(_claim(8508534.90, DOC))
    assert am.original == 7398726.0 and am.header_with_vat == 8508534.90
    assert engine._original_with_vat(_claim(8508534.90, DOC), am)[0] == 8508534.90


def test_the_claim_carries_the_latest_runs_contract_value_read(monkeypatch):
    """The header value is typed as D365 states it (VAT-inclusive on the
    client's claims); the API annotates every claim with the latest run's read
    of the contract value on both sides of VAT, so the screens can show the
    typed figure beside its counterpart instead of one unexplained number."""
    from fastapi.testclient import TestClient

    from app.domain.models import ClaimDocuments, RunResult
    from app.main import app
    from app.services import store, submissions

    claim = Claim(id="VRM-T1", po_no="PO1", contract_value=12_000_000.0, claim_type=ClaimType.periodic, origin="submitted")
    monkeypatch.setattr(submissions, "get", lambda cid: claim if cid == claim.id else None)
    monkeypatch.setattr(submissions, "list_claims", lambda: [claim])
    client = TestClient(app)
    assert client.get(f"/api/claims/{claim.id}").json()["contract_read"] is None  # no run yet

    docs = ClaimDocuments(contract=ContractDoc(contract_no="RFQ25/079", value_base=10_434_782.61, value_with_vat=12_000_000.0, value_base_derived=True, page=7, source_file="RFQ25-079.pdf"))
    store.save_run(RunResult(claim_id=claim.id, extracted=docs))
    read = client.get(f"/api/claims/{claim.id}").json()["contract_read"]
    assert read == {"value_base": 10_434_782.61, "value_with_vat": 12_000_000.0, "value_base_derived": True, "source_file": "RFQ25-079.pdf", "page": 7}
    listed = {c["id"]: c for c in client.get("/api/claims").json()}
    assert listed[claim.id]["contract_read"]["value_with_vat"] == 12_000_000.0

    # a run whose contract read is empty (nothing filed yet) annotates nothing
    store.save_run(RunResult(claim_id=claim.id, extracted=ClaimDocuments()))
    assert client.get(f"/api/claims/{claim.id}").json()["contract_read"] is None
