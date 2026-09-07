"""Change orders (أوامر التغيير) as an uploaded document: they amend the
contract value / end date every ceiling and date check runs on, and the
COC's two printed fields (قيمة طلب التغيير / قيمة العقد النهائية) are
measured against them — the client's ask, verbatim: "if a project has an
أمر تغيير with a value, add a check whether the COC has included the value
of the change or not".

Built like test_coc_rules.py: the seeded VRM-002401 (contract 155,000 base,
a final claim of 155,000, payment 1, contract end 2026-03-31), a COC
consistent by construction, exact evidence dicts, and `rule_id not in
by_rule` for a silent (not applicable) rule. Mock engine: the documents are
set directly, no extraction."""

from app.domain.models import ChangeOrderDoc, ClaimType, CocDoc, ContractDoc, Penalty, PenaltyTerm, Severity
from app.services.datasource import get_source
from app.services.pipeline import run_claim
from app.services.rules.engine import amended_contract, change_order_status

A, B, C = "boq.change_order_amends_contract", "boq.change_order_within_limits", "three_way.coc_change_order"
NEW_RULES = {A, B, C}


def _gate(claim, gate_id):
    result = run_claim(claim)
    gate = next(g for g in result.gates if g.gate == gate_id)
    return {f.rule_id: f for f in gate.findings}


def _claim(cid="VRM-002401"):
    return get_source().get_claim(cid).model_copy(deep=True)


def _coc(claim, **over) -> CocDoc:
    """A COC consistent with the claim as it stands, then overridden. The
    contract value it prints is the ORIGINAL (header × 1.15)."""
    inv = claim.documents.invoice
    base = dict(
        coc_no="COC-000000197", coc_date="2026-03-05", claim_amount=claim.claim_amount_total,
        claim_net=claim.claim_amount_base, vat_amount=claim.vat_amount, invoice_ref=inv.invoice_no,
        payment_no=claim.payment_no, claim_type=claim.claim_type.value, contract_no="RFQ24/224",
        contract_start_date="2025-11-01", contract_end_date=claim.contract_end_date,
        contract_value_with_vat=round(claim.contract_value * 1.15, 2), award_letter_no="25238997",
        site_handover_date="2025-11-01", has_delay=False, has_stoppage=False, has_observations=False,
    )
    base.update(over)
    return CocDoc(**base)


def _co(**over) -> ChangeOrderDoc:
    """CO-01: +15,500 base (10% of 155,000) on the claim's PO 4500001119."""
    base = dict(
        co_no="CO-01", co_date="2026-01-20", contract_no="", po_no="4500001119", direction="increase",
        amount_base=15500.0, amount_with_vat=17825.0, new_contract_value_base=170500.0,
        new_contract_value_with_vat=196075.0, subject_ar="إضافة أعمال", page=1, source_file="ChangeOrder-CO-01.pdf",
    )
    base.update(over)
    return ChangeOrderDoc(**base)


def _bill(claim, base: float) -> None:
    """Make the claim bill `base` (excl. VAT) with consistent VAT / total."""
    claim.claim_amount_base = base
    claim.vat_amount = round(base * 0.15, 2)
    claim.claim_amount_total = round(base * 1.15, 2)
    claim.documents.invoice.total_with_vat = claim.claim_amount_total
    claim.documents.invoice.vat_amount = claim.vat_amount


def _with_one_increase():
    """The clean case: CO-01 applied, the final claim closes the amended
    170,500, the COC prints the change (incl. VAT) and the new final value."""
    claim = _claim()
    _bill(claim, 170500.0)
    claim.documents.change_orders = [_co()]
    claim.documents.coc = _coc(claim, change_order_value=17825.0, final_contract_value_with_vat=196075.0)
    return claim


# ── nothing changes without a change order ───────────────────────────────


def test_no_change_order_and_blank_coc_fields_keep_every_new_rule_silent():
    claim = _claim()
    claim.documents.coc = _coc(claim)  # change_order_value 0 / final 0 = not printed
    boq, three = _gate(claim, "boq_match"), _gate(claim, "three_way_match")
    assert not NEW_RULES & (set(boq) | set(three))
    # the existing evidence dicts are byte-identical to what they were
    assert boq["boq.cumulative_within_contract"].evidence == {"cumulative_base": 155000.0, "contract_value": 155000.0, "remaining": 0.0}
    assert boq["boq.claim_type_consistent"].evidence == {"claim_type": "final", "contract_value": 155000.0}
    assert boq["boq.final_claim_closes_contract"].evidence == {"cumulative_base": 155000.0, "contract_value": 155000.0, "difference": 0.0}
    assert three["three_way.coc_contract_value"].evidence == {"coc_value_with_vat": 178250.0, "contract_value_with_vat": 178250.0}
    final = _gate(claim, "final_check")
    assert final["final.coc_contract_end"].evidence == {"coc_end_date": "2026-03-31", "contract_end": "2026-03-31"}
    assert "amended_end_date" not in final["final.delay_from_dates"].evidence
    assert "amended" not in boq["boq.cumulative_within_contract"].detail_en


def test_seeded_claims_carry_no_change_order_finding():
    for cid in ("VRM-002401", "VRM-002402"):
        result = run_claim(_claim(cid))
        ids = {f.rule_id for g in result.gates for f in g.findings}
        assert not ids & NEW_RULES, cid


def test_no_change_order_but_coc_prints_a_change_value_warns():
    claim = _claim()
    claim.documents.coc = _coc(claim, change_order_value=17825.0, final_contract_value_with_vat=196075.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.warn
    assert "upload" in f.detail_en and "أمر التغيير" in f.detail_ar
    assert f.evidence == {"coc_change_order_value": 17825.0, "coc_final_contract_value": 196075.0}
    assert not {A, B} & set(_gate(claim, "boq_match"))


# ── one increase ─────────────────────────────────────────────────────────


def test_one_increase_reflected_on_the_coc_passes_and_amends_the_ceiling():
    claim = _with_one_increase()
    boq = _gate(claim, "boq_match")
    a = boq[A]
    assert a.severity is Severity.ok
    assert a.evidence == {
        "change_orders": [{
            "document": "change_order", "file": "ChangeOrder-CO-01.pdf", "page": 1, "co_no": "CO-01", "co_date": "2026-01-20",
            "direction": "increase", "amount_base": 15500.0, "amount_with_vat": 17825.0, "new_contract_value_with_vat": 196075.0,
            "new_end_date": "", "applied": True,
        }],
        "change_orders_total": 15500.0,
        "amended_contract_value": 170500.0,
    }
    assert boq[B].severity is Severity.ok and boq[B].evidence["increase_limit"] == 15500.0
    # the ceiling checks run on the amended value and show it
    cum = boq["boq.cumulative_within_contract"]
    assert cum.severity is Severity.ok
    assert cum.evidence == {"cumulative_base": 170500.0, "contract_value": 155000.0, "remaining": 0.0, "change_orders_total": 15500.0, "amended_contract_value": 170500.0}
    assert "CO-01" in cum.detail_en and "170,500.00" in cum.detail_en and "CO-01" in cum.detail_ar
    assert boq["boq.claim_type_consistent"].severity is Severity.ok
    assert boq["boq.claim_type_consistent"].evidence["amended_contract_value"] == 170500.0
    closes = boq["boq.final_claim_closes_contract"]
    assert closes.severity is Severity.ok and closes.evidence["amended_contract_value"] == 170500.0
    three = _gate(claim, "three_way_match")
    c = three[C]
    assert c.severity is Severity.ok and c.evidence["basis"] == "with_vat"
    assert c.evidence["expected_final_contract_value_with_vat"] == 196075.0
    assert c.evidence["change_orders"][0]["co_no"] == "CO-01"
    # the COC restates the ORIGINAL contract value: still the contract's value
    cv = three["three_way.coc_contract_value"]
    assert cv.severity is Severity.ok
    assert cv.evidence == {"coc_value_with_vat": 178250.0, "contract_value_with_vat": 178250.0, "change_orders_total_with_vat": 17825.0, "amended_contract_value_with_vat": 196075.0}
    # …and a COC printing the amended value there is accepted too
    claim.documents.coc = _coc(claim, contract_value_with_vat=196075.0, change_order_value=17825.0, final_contract_value_with_vat=196075.0)
    assert _gate(claim, "three_way_match")["three_way.coc_contract_value"].severity is Severity.ok


def test_without_the_change_order_the_same_final_claim_is_not_final():
    """The amended ceiling matters: the claim that closes 170,500 is, against
    the original 155,000, an overshoot."""
    claim = _with_one_increase()
    claim.documents.change_orders = []
    boq = _gate(claim, "boq_match")
    assert boq["boq.cumulative_within_contract"].severity is Severity.fail
    assert boq["boq.cumulative_within_contract"].evidence["remaining"] == -15500.0


def test_coc_issued_without_the_change_order_fails():
    """The client's case: the change order is signed, the COC prints change
    value 0.00 and the stale final value."""
    claim = _with_one_increase()
    claim.documents.coc = _coc(claim, change_order_value=0.0, final_contract_value_with_vat=178250.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.fail
    assert "issued without the change order" in f.detail_en and "CO-01" in f.detail_en
    assert "17,825.00" in f.detail_en and "196,075.00" in f.detail_en
    assert "صدر المحضر دون إدراج أمر التغيير" in f.detail_ar and "CO-01" in f.detail_ar
    assert f.evidence["coc_change_order_value"] == 0.0 and f.evidence["coc_final_contract_value"] == 178250.0
    assert f.evidence["basis"] is None


def test_coc_printing_neither_new_field_is_not_applicable():
    claim = _with_one_increase()
    claim.documents.coc = _coc(claim, change_order_value=0.0, final_contract_value_with_vat=0.0)
    assert C not in _gate(claim, "three_way_match")


def test_coc_change_value_on_base_basis_passes_with_basis_base():
    claim = _with_one_increase()
    claim.documents.coc = _coc(claim, change_order_value=15500.0, final_contract_value_with_vat=196075.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.ok and f.evidence["basis"] == "base"


def test_change_value_right_final_value_wrong_fails_with_both_figures():
    claim = _with_one_increase()
    claim.documents.coc = _coc(claim, change_order_value=17825.0, final_contract_value_with_vat=186075.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.fail
    assert "186,075.00" in f.detail_en and "196,075.00" in f.detail_en and "-10,000.00" in f.detail_en
    assert "186,075.00" in f.detail_ar and "196,075.00" in f.detail_ar
    assert f.evidence["basis"] == "with_vat" and f.evidence["coc_final_contract_value"] == 186075.0


# ── two change orders ────────────────────────────────────────────────────


def _with_two():
    """CO-01 +15,500 and CO-02 −6,200 (4%): net +9,300 base / +10,695 incl.
    VAT; amended 164,300 / 188,945. The claim bills 164,300 (final)."""
    claim = _claim()
    _bill(claim, 164300.0)
    claim.documents.change_orders = [
        _co(),
        _co(co_no="CO-02", co_date="2026-02-10", direction="decrease", amount_base=6200.0, amount_with_vat=7130.0,
            new_contract_value_base=164300.0, new_contract_value_with_vat=188945.0, subject_ar="حذف أعمال", source_file="ChangeOrder-CO-02.pdf"),
    ]
    return claim


def test_two_change_orders_coc_shows_the_sum_passes():
    claim = _with_two()
    claim.documents.coc = _coc(claim, change_order_value=10695.0, final_contract_value_with_vat=188945.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.ok and f.evidence["basis"] == "with_vat"
    assert f.evidence["change_orders_total_with_vat"] == 10695.0 and f.evidence["change_orders_total"] == 9300.0
    assert _gate(claim, "boq_match")["boq.final_claim_closes_contract"].evidence["amended_contract_value"] == 164300.0


def test_two_change_orders_coc_shows_only_the_latest_warns_naming_the_other():
    claim = _with_two()
    # D365 logged CO-02 only: the print carries its (signed) value and a final value without CO-01
    claim.documents.coc = _coc(claim, change_order_value=-7130.0, final_contract_value_with_vat=171120.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.warn
    assert "CO-02 alone" in f.detail_en and "CO-01" in f.detail_en and "not included" in f.detail_en
    assert "CO-01" in f.detail_ar and "غير مدرجة" in f.detail_ar
    assert f.evidence["basis"] is None
    # printed as an absolute figure: the same reading
    claim.documents.coc = _coc(claim, change_order_value=7130.0, final_contract_value_with_vat=171120.0)
    assert _gate(claim, "three_way_match")[C].severity is Severity.warn


def test_two_change_orders_coc_shows_neither_fails():
    claim = _with_two()
    claim.documents.coc = _coc(claim, change_order_value=0.0, final_contract_value_with_vat=178250.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.fail and "CO-01, CO-02" in f.detail_en


def test_coc_change_value_matching_nothing_fails():
    claim = _with_two()
    claim.documents.coc = _coc(claim, change_order_value=12345.0, final_contract_value_with_vat=188945.0)
    f = _gate(claim, "three_way_match")[C]
    assert f.severity is Severity.fail and "does not match" in f.detail_en


# ── decreases, foreign orders, unreadable amounts ────────────────────────


def test_decrease_shrinks_the_ceiling():
    claim = _claim()
    claim.claim_type = ClaimType.periodic
    _bill(claim, 130000.0)  # fits the original 155,000, not the amended 124,000
    claim.documents.change_orders = [_co(co_no="CO-02", direction="decrease", amount_base=31000.0, amount_with_vat=35650.0,
                                        new_contract_value_base=124000.0, new_contract_value_with_vat=142600.0)]
    boq = _gate(claim, "boq_match")
    cum = boq["boq.cumulative_within_contract"]
    assert cum.severity is Severity.fail
    assert cum.evidence == {"cumulative_base": 130000.0, "contract_value": 155000.0, "remaining": -6000.0, "change_orders_total": -31000.0, "amended_contract_value": 124000.0}
    assert boq[B].severity is Severity.ok and boq[B].evidence["decreases_total"] == 31000.0
    # a final claim must close the AMENDED value
    claim.claim_type = ClaimType.final
    _bill(claim, 124000.0)
    boq = _gate(claim, "boq_match")
    assert boq["boq.claim_type_consistent"].severity is Severity.ok
    closes = boq["boq.final_claim_closes_contract"]
    assert closes.severity is Severity.ok and closes.evidence["amended_contract_value"] == 124000.0
    _bill(claim, 155000.0)  # closing the ORIGINAL value now overshoots
    assert _gate(claim, "boq_match")["boq.cumulative_within_contract"].severity is Severity.fail


def test_change_order_for_another_contract_is_excluded():
    claim = _with_one_increase()
    foreign = _co(co_no="CO-99", po_no="4500009999", contract_no="RFQ26/099", amount_base=50000.0, amount_with_vat=57500.0, source_file="ChangeOrder-CO-99.pdf")
    claim.documents.change_orders = [_co(), foreign]
    boq = _gate(claim, "boq_match")
    a = boq[A]
    assert a.severity is Severity.fail
    assert "CO-99" in a.detail_en and "RFQ26/099" in a.detail_en and "excluded" in a.detail_en
    assert [(r["co_no"], r["applied"]) for r in a.evidence["change_orders"]] == [("CO-01", True), ("CO-99", False)]
    assert a.evidence["amended_contract_value"] == 170500.0  # CO-99's 50,000 never entered the ceiling
    assert boq["boq.cumulative_within_contract"].evidence["amended_contract_value"] == 170500.0
    # C compares against the applied ones only: the COC carrying CO-01 alone passes
    c = _gate(claim, "three_way_match")[C]
    assert c.severity is Severity.ok and [r["co_no"] for r in c.evidence["change_orders"]] == ["CO-01"]
    # the reference may be the contract number instead of the PO, in any punctuation / reading order
    claim.documents.contract = ContractDoc(contract_no="RFQ24/224", value_base=155000.0)
    claim.documents.change_orders = [_co(po_no="", contract_no="224-RFQ24")]
    assert _gate(claim, "boq_match")[A].severity is Severity.ok
    assert change_order_status(_co(po_no="", contract_no="rfq 24 224"), {"RFQ24224"}) == "matched"


def test_change_order_with_no_reference_on_either_side_is_applied_with_a_warning():
    claim = _with_one_increase()
    claim.documents.change_orders = [_co(po_no="", contract_no="")]
    a = _gate(claim, "boq_match")[A]
    assert a.severity is Severity.warn and "verify it belongs" in a.detail_en
    assert a.evidence["amended_contract_value"] == 170500.0
    # the other way round: the claim names no contract / PO at all
    claim.po_no = claim.project_no = ""
    claim.documents.coc.contract_no = ""
    claim.documents.change_orders = [_co()]
    assert _gate(claim, "boq_match")[A].severity is Severity.warn


def test_unreadable_amount_warns_and_is_excluded():
    claim = _with_one_increase()
    claim.documents.change_orders = [_co(), _co(co_no="CO-05", amount_base=0.0, amount_with_vat=0.0, new_contract_value_base=0.0, new_contract_value_with_vat=0.0)]
    boq = _gate(claim, "boq_match")
    a = boq[A]
    assert a.severity is Severity.warn
    assert "CO-05" in a.detail_en and "verify the document" in a.detail_en and "تُراجع الوثيقة" in a.detail_ar
    assert [(r["co_no"], r["applied"]) for r in a.evidence["change_orders"]] == [("CO-01", True), ("CO-05", False)]
    assert boq["boq.cumulative_within_contract"].evidence["amended_contract_value"] == 170500.0
    # only the with-VAT figure printed: the base is derived at 15%
    claim.documents.change_orders = [_co(amount_base=0.0, amount_with_vat=17825.0)]
    assert _gate(claim, "boq_match")[A].severity is Severity.ok
    assert _gate(claim, "boq_match")["boq.cumulative_within_contract"].evidence["amended_contract_value"] == 170500.0


# ── extension ────────────────────────────────────────────────────────────


def test_extension_change_order_moves_the_deadline():
    claim = _claim()
    claim.documents.change_orders = [_co(co_no="CO-03", direction="", amount_base=0.0, amount_with_vat=0.0, new_contract_value_base=0.0,
                                        new_contract_value_with_vat=0.0, new_end_date="2026-04-30", subject_ar="تمديد مدة العقد")]
    claim.documents.coc = _coc(claim, coc_date="2026-04-20")  # 20 days after the original 2026-03-31
    claim.documents.contract = ContractDoc(
        contract_no="RFQ24/224", end_date="2026-03-31", value_base=155000.0,
        penalty_terms=[PenaltyTerm(kind="delay", rate_percent=1.0, per="day", basis="قيمة العقد", cap_percent=10.0, text_ar="غرامة", ref="5")],
    )
    boq = _gate(claim, "boq_match")
    assert boq[A].severity is Severity.ok and boq[A].evidence["amended_end_date"] == "2026-04-30"
    assert "change_orders_total" not in boq[A].evidence  # no value: the ceiling is untouched
    assert B not in boq and "amended_contract_value" not in boq["boq.cumulative_within_contract"].evidence
    final = _gate(claim, "final_check")
    d = final["final.delay_from_dates"]
    assert d.severity is Severity.ok and d.evidence["delay_days"] == 0
    assert d.evidence["contract_end"] == "2026-03-31" and d.evidence["amended_end_date"] == "2026-04-30"
    assert "extended to 2026-04-30" in d.detail_en and "مُدِّدت" in d.detail_ar
    # the COC prints the original deadline (a print from before the change) or the new one: both are the contract's
    e = final["final.coc_contract_end"]
    assert e.severity is Severity.ok and e.evidence == {"coc_end_date": "2026-03-31", "contract_end": "2026-03-31", "amended_end_date": "2026-04-30"}
    assert "CO-03" in e.detail_en
    claim.documents.coc = _coc(claim, coc_date="2026-04-20", contract_end_date="2026-04-30")
    final = _gate(claim, "final_check")
    assert final["final.coc_contract_end"].severity is Severity.ok
    # penalties inference follows the amended date: on time, no penalty due
    p = final["final.penalties_vs_contract"]
    assert p.severity is Severity.ok and p.evidence["delay_days"] == 0 and p.evidence["amended_end_date"] == "2026-04-30"
    # a third date is still not the contract's
    claim.documents.coc = _coc(claim, coc_date="2026-04-20", contract_end_date="2026-06-30")
    assert _gate(claim, "final_check")["final.coc_contract_end"].severity is Severity.fail
    # without the extension the same COC date is 20 days late
    claim.documents.change_orders = []
    claim.documents.coc = _coc(claim, coc_date="2026-04-20")
    d = _gate(claim, "final_check")["final.delay_from_dates"]
    assert d.severity is Severity.fail and d.evidence["delay_days"] == 20 and "amended_end_date" not in d.evidence


def test_extension_coc_month_first_anchor_holds_against_the_new_deadline():
    claim = _claim()
    claim.contract_end_date = "2026-07-01"
    claim.documents.change_orders = [_co(co_no="CO-03", direction="", amount_base=0.0, amount_with_vat=0.0, new_end_date="2026-08-01")]
    # the COC prints the EXTENDED deadline in month/day order: "08/01/2026" read day-first as 8 January
    claim.documents.coc = _coc(claim, contract_end_date="2026-01-08", coc_date="2026-01-07")
    f = _gate(claim, "final_check")["final.coc_contract_end"]
    assert f.severity is Severity.ok and f.evidence["date_order"] == "month-first" and f.evidence["coc_end_date"] == "2026-08-01"


# ── limits and the double-count guard ────────────────────────────────────


def test_increase_above_ten_percent_or_decrease_above_twenty_warns_but_applies():
    claim = _claim()
    claim.claim_type = ClaimType.periodic
    _bill(claim, 100000.0)
    claim.documents.change_orders = [_co(amount_base=20000.0, amount_with_vat=23000.0)]  # 12.9%
    boq = _gate(claim, "boq_match")
    b = boq[B]
    assert b.severity is Severity.warn and "exceed 10%" in b.detail_en and "10٪" in b.detail_ar
    assert b.evidence == {"contract_value": 155000.0, "increases_total": 20000.0, "decreases_total": 0.0, "amended_contract_value": 175000.0,
                          "already_included": False, "increase_limit": 15500.0, "decrease_limit": 31000.0}
    assert boq["boq.cumulative_within_contract"].evidence["amended_contract_value"] == 175000.0  # still applied
    claim.documents.change_orders = [_co(direction="decrease", amount_base=40000.0, amount_with_vat=46000.0)]  # 25.8%
    b = _gate(claim, "boq_match")[B]
    assert b.severity is Severity.warn and "exceed 20%" in b.detail_en and b.evidence["amended_contract_value"] == 115000.0
    claim.documents.change_orders = [_co(amount_base=15500.0), _co(co_no="CO-02", direction="decrease", amount_base=31000.0)]  # exactly at both limits
    assert _gate(claim, "boq_match")[B].severity is Severity.ok


def test_reviewer_typed_the_amended_value_is_not_doubled():
    claim = _with_one_increase()
    claim.documents.contract = ContractDoc(contract_no="RFQ24/224", value_base=155000.0, value_with_vat=178250.0)
    claim.contract_value = 170500.0  # the header already carries 155,000 + 15,500
    boq = _gate(claim, "boq_match")
    b = boq[B]
    assert b.severity is Severity.warn and "already includes" in b.detail_en and "مسبقاً" in b.detail_ar
    assert b.evidence["already_included"] is True and b.evidence["contract_value"] == 155000.0
    cum = boq["boq.cumulative_within_contract"]
    assert cum.evidence == {"cumulative_base": 170500.0, "contract_value": 170500.0, "remaining": 0.0, "change_orders_total": 15500.0, "amended_contract_value": 170500.0}
    assert "already includes" in cum.detail_en
    am = amended_contract(claim)
    assert am.already_included and am.original == 155000.0 and am.value == 170500.0
    # the COC's final value is still original + change, whichever way the header was typed
    c = _gate(claim, "three_way_match")[C]
    assert c.severity is Severity.ok and c.evidence["expected_final_contract_value_with_vat"] == 196075.0
    # without the contract document's base there is nothing to compare the header to: added once
    claim.documents.contract = None
    assert amended_contract(claim).value == 186000.0


def test_same_change_order_uploaded_twice_counts_once():
    claim = _with_one_increase()
    claim.documents.change_orders = [_co(), _co(source_file="ChangeOrder-CO-01 (2).pdf", page=1), _co(co_no="co 01")]
    boq = _gate(claim, "boq_match")
    assert boq[A].evidence["amended_contract_value"] == 170500.0
    assert [r["co_no"] for r in boq[A].evidence["change_orders"]] == ["CO-01"]
    assert _gate(claim, "three_way_match")[C].severity is Severity.ok


def test_penalty_cap_basis_uses_the_amended_value():
    claim = _claim()
    claim.claim_type = ClaimType.periodic
    claim.documents.contract = ContractDoc(
        contract_no="RFQ24/224", end_date="2026-03-31", value_base=155000.0,
        penalty_terms=[PenaltyTerm(kind="delay", rate_percent=10.0, per="", basis="قيمة العقد", cap_percent=20.0, text_ar="غرامة", ref="5")],
    )
    claim.documents.coc = _coc(claim, coc_date="2026-04-10", has_delay=True, delay_days=10)
    claim.documents.penalties = [Penalty(reason_ar="غرامة تأخير", amount=33000.0, date="2026-04-10")]  # > 20% of 155,000, < 20% of 170,500
    assert _gate(claim, "final_check")["final.penalties_vs_contract"].severity is Severity.fail
    claim.documents.change_orders = [_co()]
    p = _gate(claim, "final_check")["final.penalties_vs_contract"]
    # the ceiling the record was measured against is always on the card — here 20% of the AMENDED value
    assert p.severity is Severity.ok and p.evidence["amended_contract_value"] == 170500.0
    assert p.evidence["cap_basis_amount"] == 170500.0 and p.evidence["cap_amount"] == 34100.0


def test_no_contract_value_keeps_the_ceiling_unknown_and_limits_silent():
    claim = _with_one_increase()
    claim.contract_value = 0.0
    boq = _gate(claim, "boq_match")
    assert boq[A].severity is Severity.ok and boq[A].evidence["amended_contract_value"] is None
    assert B not in boq
    assert boq["boq.cumulative_within_contract"].severity is Severity.warn
    assert boq["boq.cumulative_within_contract"].evidence["contract_value"] is None
    # rule C can still check the change value, not the final value
    c = _gate(claim, "three_way_match")[C]
    assert c.severity is Severity.ok and c.evidence["expected_final_contract_value_with_vat"] == 0.0


def test_signed_values_derive_the_missing_vat_side():
    co = ChangeOrderDoc(direction="decrease", amount_base=1000.0)
    assert co.signed_base() == -1000.0 and co.signed_with_vat() == -1150.0
    co = ChangeOrderDoc(direction="increase", amount_with_vat=1150.0)
    assert co.base_value() == 1000.0 and co.signed_base() == 1000.0
    assert ChangeOrderDoc().signed_base() == 0.0
