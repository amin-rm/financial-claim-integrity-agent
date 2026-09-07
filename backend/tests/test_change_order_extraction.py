"""The change-order section through the reader's deterministic plumbing —
no network: validation and coercion, page rebasing and source stamping on
list items, de-duplication by number, the key-field verify on a list
section, the text-layer witnesses (identifier and arithmetic), and the ERP
merge. Model calls are exercised by the live verification step, not here."""

from pathlib import Path

import pytest

from app.domain.models import ChangeOrderDoc, Claim, ClaimDocuments
from app.services.extraction import gpt_vision as gv
from app.services.extraction import text_layer as tl
from app.services.extraction.common import merge_erp


def _read(**docs):
    return gv.validate_read({"anchors": {}, **docs})


def _co(**over):
    co = {
        "co_no": "CO-01", "co_date": "2026-07-01", "contract_no": "RFQ26/042", "po_no": "PO26-00214", "direction": "increase",
        "amount_base": 62000.0, "amount_with_vat": 71300.0, "new_contract_value_base": 682000.0, "new_contract_value_with_vat": 784300.0,
        "new_end_date": "", "subject_ar": "إضافة أعمال", "page": 1,
    }
    co.update(over)
    return co


# ── validate_read ────────────────────────────────────────────────────────


def test_validate_read_coerces_the_change_order_section():
    out = gv.validate_read({
        "change_orders": [
            _co(direction="زيادة", co_date="01-07-2026", page=2),  # Arabic direction word, printed day-first date
            _co(co_no="CO-02", direction="", amount_base=-31000.0, amount_with_vat=-35650.0, new_contract_value_base=651000.0,
                new_contract_value_with_vat=748650.0, subject_ar="حذف أعمال", page=2),  # sign carries the direction
            _co(co_no="CO-03", direction="تمديد", amount_base=0, amount_with_vat=0, new_contract_value_base=0,
                new_contract_value_with_vat=0, new_end_date="31/01/2027", subject_ar="تمديد مدة العقد"),
            {"co_no": "", "co_date": "", "direction": "", "amount_base": 0, "amount_with_vat": 0, "page": 0},  # placeholder row
        ],
        "coc": {"coc_no": "COC-1", "change_order_value": 71300.0, "final_contract_value_with_vat": 784300.0},
    }, page_offset=3)
    cos = out["docs"]["change_orders"]
    assert [(c["co_no"], c["direction"], c["amount_base"], c["page"]) for c in cos] == [
        ("CO-01", "increase", 62000.0, 5), ("CO-02", "decrease", 31000.0, 5), ("CO-03", "", 0.0, 4),
    ]
    assert cos[0]["co_date"] == "2026-07-01" and cos[2]["new_end_date"] == "2027-01-31"
    assert cos[1]["amount_with_vat"] == 35650.0  # positive; the direction carries the sign
    assert out["docs"]["coc"]["change_order_value"] == 71300.0 and out["docs"]["coc"]["final_contract_value_with_vat"] == 784300.0
    assert gv.change_direction("Decrease") == "decrease" and gv.change_direction("أعمال إضافية") == "increase" and gv.change_direction("", 5.0) == ""


def test_validate_read_repairs_a_one_figure_or_crossed_vat_pair_on_a_change_order():
    out = _read(change_orders=[_co(amount_base=71300.0, amount_with_vat=71300.0)])  # the incl-VAT figure read into both
    assert out["docs"]["change_orders"][0]["amount_base"] == 62000.0
    out = _read(change_orders=[_co(new_contract_value_base=784300.0, new_contract_value_with_vat=682000.0)])  # crossed
    co = out["docs"]["change_orders"][0]
    assert (co["new_contract_value_base"], co["new_contract_value_with_vat"]) == (682000.0, 784300.0)
    out = _read(change_orders=[_co()])
    assert out["docs"]["change_orders"][0]["amount_base"] == 62000.0  # a consistent pair is untouched
    assert ClaimDocuments.model_validate(out["docs"]).change_orders[0].signed_with_vat() == 71300.0


def test_stamp_source_names_the_file_on_every_change_order():
    docs = gv.stamp_source(_read(change_orders=[_co(), _co(co_no="CO-02", page=2)])["docs"], "ChangeOrder-CO-04_two-in-one.pdf")
    assert [c["source_file"] for c in docs["change_orders"]] == ["ChangeOrder-CO-04_two-in-one.pdf"] * 2
    assert ClaimDocuments.model_validate(docs).change_orders[1].page == 2


# ── merge and de-duplication ─────────────────────────────────────────────


def test_merge_reads_dedupes_change_orders_by_number_keeping_the_fuller_reading():
    a = gv.stamp_source(_read(change_orders=[_co(page=1), _co(co_no="CO-02", amount_base=31000.0, amount_with_vat=35650.0, direction="decrease", page=2)])["docs"], "Two-in-one.pdf")
    b = gv.stamp_source(_read(change_orders=[_co(co_date="", new_contract_value_with_vat=0.0, page=1)])["docs"], "CO-01.pdf")  # the same order, a thinner read
    c = gv.stamp_source(_read(change_orders=[_co(co_no="co 01", page=1)])["docs"], "CO-01 (2).pdf")  # the same number, another punctuation
    m = gv.merge_reads([{"docs": b, "anchors": {}}, {"docs": a, "anchors": {}}, {"docs": c, "anchors": {}}])["docs"]
    assert [(co["co_no"], co["source_file"]) for co in m["change_orders"]] == [("CO-01", "Two-in-one.pdf"), ("CO-02", "Two-in-one.pdf")]
    assert m["change_orders"][0]["co_date"] == "2026-07-01"  # the fuller reading won
    # orders without a number cannot be told apart: all kept, in order
    rows = [_co(co_no=""), _co(co_no="", amount_base=1.0), _co()]
    assert [r["amount_base"] for r in gv.dedupe_change_orders(rows)] == [62000.0, 1.0, 62000.0]


def test_change_order_read_from_the_contract_slot_still_lands():
    """A change order dropped into the contract/BoQ slot by mistake: the
    reader reads every section from every file, so it is applied all the
    same."""
    contract = _read(contract={"contract_no": "RFQ26/042", "value_base": 620000.0, "page": 1}, change_orders=[_co()])
    docs = gv.to_documents(gv.merge_reads([contract]))
    assert docs.contract.contract_no == "RFQ26/042" and [c.co_no for c in docs.change_orders] == ["CO-01"]


# ── key-field verify on the list section ─────────────────────────────────


def test_key_fields_land_on_the_change_order_with_the_same_number(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(gv, "call_json", lambda *a, **k: {
        "coc": {"coc_no": "COC-1", "change_order_value": "71,300.00", "final_contract_value_with_vat": 784300},
        "change_orders": [
            {"co_no": "CO-01", "co_date": "01/07/2026", "amount_base": 62000, "amount_with_vat": "71,300.00", "new_contract_value_with_vat": 784300},
            {"co_no": "CO-09", "amount_base": 1.0},  # not in the full read: never added
            {"co_no": "", "amount_base": 2.0},  # no number: dropped
        ],
    })
    monkeypatch.setattr(gv, "unit_blocks", lambda unit: [])
    key = gv.read_key_fields(gv.Unit(path=Path("x.pdf"), doc_type="change_order"), client=object())
    assert key["coc"] == {"coc_no": "COC-1", "change_order_value": 71300.0, "final_contract_value_with_vat": 784300.0}
    assert key["change_orders"] == [
        {"co_no": "CO-01", "co_date": "2026-07-01", "amount_base": 62000.0, "amount_with_vat": 71300.0, "new_contract_value_with_vat": 784300.0},
        {"co_no": "CO-09", "amount_base": 1.0},
    ]
    full = _read(change_orders=[_co(amount_with_vat=71800.0, co_date="2026-07-01")])  # a digit slip on the incl-VAT figure
    out = gv.apply_key_fields(full, key)
    co = out["docs"]["change_orders"][0]
    assert co["amount_with_vat"] == 71300.0 and co["co_no"] == "CO-01" and co["co_date"] == "2026-07-01"
    assert len(out["docs"]["change_orders"]) == 1  # CO-09 was not conjured
    # one order in the file whose number the two reads render differently: still the same order
    full = _read(change_orders=[_co(co_no="CO-1", amount_base=26000.0)])
    one = {"change_orders": [key["change_orders"][0]]}
    assert gv.apply_key_fields(full, one)["docs"]["change_orders"][0]["amount_base"] == 62000.0
    full = _read(change_orders=[_co(co_no="CO-1", amount_base=26000.0), _co(co_no="CO-2")])
    assert gv.apply_key_fields(full, one)["docs"]["change_orders"][0]["amount_base"] == 26000.0  # two orders: no guessing
    # a slip only in a verified field is no disagreement between two passes
    a = _read(change_orders=[_co()])["docs"]
    b = _read(change_orders=[_co(amount_with_vat=71800.0)])["docs"]
    assert not gv._same(a, b) and gv._same(gv._without_key_fields(a), gv._without_key_fields(b))
    c = _read(change_orders=[_co(new_end_date="2027-01-31")])["docs"]  # a field the verify read does not settle still is
    assert not gv._same(gv._without_key_fields(a), gv._without_key_fields(c))


# ── text-layer witnesses ─────────────────────────────────────────────────

CO_TEXT = (
    "Change Order — رييغت رمأ\nCO-01 : رييغتلا رمأ مقر 01-07-2026 : خيراتلا\n"
    "RFQ26/042 : دقعلا مقر PO26-00214 : ءارشلا رمأ\n"
    "620,000.00 713,000.00\n62,000.00 71,300.00\n682,000.00 784,300.00\n"
)


def test_a_digit_slip_in_the_change_order_number_or_reference_is_rescued():
    docs = {"change_orders": [_co(co_no="CO-10", po_no="PO26-00241")]}  # transposed number and PO
    fixed = tl.reconcile(docs, CO_TEXT)
    assert docs["change_orders"][0]["co_no"] == "CO-01" and docs["change_orders"][0]["po_no"] == "PO26-00214"
    assert len(fixed) == 2 and all(f.startswith("change_orders[0].") for f in fixed)


def test_a_digit_slip_in_the_change_amount_is_rescued_through_the_arithmetic_gate():
    docs = {"change_orders": [_co(amount_with_vat=71800.0)]}  # 71,800 is not on the page; 71,300 is and makes 62,000 × 1.15
    assert tl.reconcile(docs, CO_TEXT) == ["change_orders[0].amount_with_vat: 71800.0 -> 71300.0"]
    docs = {"change_orders": [_co(new_contract_value_base=628000.0)]}  # transposed new value: the implied original no longer agrees
    tl.reconcile(docs, CO_TEXT)
    assert docs["change_orders"][0]["new_contract_value_base"] == 682000.0
    # consistent as read: untouched; a value the text prints is never "corrected"
    docs = {"change_orders": [_co()]}
    assert tl.reconcile(docs, CO_TEXT) == []
    assert tl.change_order_consistent(_co()) is True
    assert tl.change_order_consistent(_co(amount_with_vat=0.0, new_contract_value_with_vat=0.0)) is None
    assert tl.change_order_consistent(_co(co_no="CO-02", direction="decrease", amount_base=31000.0, amount_with_vat=35650.0,
                                          new_contract_value_base=589000.0, new_contract_value_with_vat=677350.0)) is True


def test_a_scan_without_a_text_layer_is_a_no_op_for_change_orders():
    docs = {"change_orders": [_co(co_no="CO-10", amount_with_vat=71800.0)]}
    assert tl.reconcile(docs, "") == [] and tl.reconcile(docs, "scan noise ١٢") == []
    assert docs["change_orders"][0] == _co(co_no="CO-10", amount_with_vat=71800.0)


COC_TEXT = (
    "Certificate of Completion — زاجنلإا رضحم\nCOC-000000355 : زاجنلإا رضحم مقر\n"
    "71,300.00 : رييغتلا بلط ةميق 784,300.00 : (ةبيرضلا لماش) ةيئاهنلا دقعلا ةميق\n"
    "RFQ26/042 2026-05-01 2026-11-30 713,000.00\n200,000.00 30,000.00 230,000.00\n"
)


def _coc(**over):
    coc = {"coc_no": "COC-000000355", "claim_amount": 230000.0, "claim_net": 200000.0, "vat_amount": 30000.0,
           "contract_value_with_vat": 713000.0, "change_order_value": 71300.0, "final_contract_value_with_vat": 784300.0}
    coc.update(over)
    return coc


def test_a_digit_slip_in_the_coc_change_fields_is_rescued_the_same_silent_way():
    docs = {"coc": _coc(final_contract_value_with_vat=748300.0)}  # transposed final value
    assert tl.reconcile(docs, COC_TEXT) == ["coc.final_contract_value_with_vat: 748300.0 -> 784300.0"]
    docs = {"coc": _coc(change_order_value=71800.0)}
    tl.reconcile(docs, COC_TEXT)
    assert docs["coc"]["change_order_value"] == 71300.0
    # a signed (decrease) change value keeps its sign through the repair
    text = COC_TEXT.replace("71,300.00 : ", "-35,650.00 : ").replace("784,300.00 : ", "677,350.00 : ")
    docs = {"coc": _coc(change_order_value=-35560.0, final_contract_value_with_vat=677350.0)}
    tl.reconcile(docs, text)
    assert docs["coc"]["change_order_value"] == -35650.0
    # the minus the RTL print pushes behind the digits ("35,650.00-") and the
    # reader drops: restored when the text carries it and the sum then adds up
    docs = {"coc": _coc(change_order_value=35650.0, final_contract_value_with_vat=677350.0)}
    assert tl.reconcile(docs, text) == ["coc.change_order_value: 35650.0 -> -35650.0 (printed minus)"]
    docs = {"coc": _coc(change_order_value=35650.0, final_contract_value_with_vat=748650.0)}  # an increase that adds up: no flip
    assert tl.reconcile(docs, text.replace("-35,650.00", "35,650.00")) == [] and docs["coc"]["change_order_value"] == 35650.0
    # the two arithmetic groups are gated on their own: the claim side is
    # repaired even when the change side genuinely does not add up
    docs = {"coc": _coc(claim_amount=2300000.0, final_contract_value_with_vat=774300.0)}  # the wrong-final fixture, plus a slip
    tl.reconcile(docs, COC_TEXT.replace("784,300.00", "774,300.00"))
    assert docs["coc"]["claim_amount"] == 230000.0 and docs["coc"]["final_contract_value_with_vat"] == 774300.0
    # a COC without the change fields, or with 0.00 (the client's case), has no gate on them
    assert tl.coc_change_consistent(_coc(change_order_value=0.0, final_contract_value_with_vat=713000.0)) is None
    assert tl.coc_consistent(_coc()) is True and tl.coc_consistent(_coc(change_order_value=62000.0)) is True  # excl-VAT print also adds up


LATEST_ONLY = Path(__file__).resolve().parents[2] / "supporting_docs" / "test_scenarios" / "demo-vendor" / "change-orders" / "COC-Alwaha_latest-only.pdf"


@pytest.mark.skipif(not LATEST_ONLY.exists(), reason="fixture COC absent")
def test_real_fixture_restores_the_minus_the_rtl_print_hides():
    """The latest-only COC prints قيمة طلب التغيير as −28,520.00; the RTL
    layout leaves "28520.00 - :" in the text layer and the vision read
    returns +28,520 (seen live, 2026-09-07). The witness puts the sign back."""
    pytest.importorskip("pypdfium2")
    text = tl.pages_text(LATEST_ONLY, 0, 1)
    assert tl.printed_negative(tl.normalize(text), 28520.0)
    assert not tl.printed_negative(tl.normalize(text), 684480.0)  # the final value is printed positive
    docs = {"coc": {"coc_no": "COC-000000355", "contract_value_with_vat": 713000.0, "change_order_value": 28520.0, "final_contract_value_with_vat": 684480.0}}
    assert tl.reconcile(docs, text) == ["coc.change_order_value: 28520.0 -> -28520.0 (printed minus)"]
    assert docs["coc"]["change_order_value"] == -28520.0


# ── ERP merge ────────────────────────────────────────────────────────────


def test_merge_erp_keeps_seeded_change_orders_only_when_the_read_has_none():
    claim = Claim(id="VRM-1")
    seeded = ChangeOrderDoc(co_no="CO-ERP", amount_base=1.0)
    claim.documents.change_orders = [seeded]
    assert merge_erp(ClaimDocuments(), claim).change_orders == [seeded]
    read = ClaimDocuments(change_orders=[ChangeOrderDoc(co_no="CO-01", amount_base=62000.0)])
    assert [c.co_no for c in merge_erp(read, claim).change_orders] == ["CO-01"]
