"""Rules-as-data engine.

The procedure document (SP-01-04-05-02) defines only the choreography — the
actual validation rules live in law, ZATCA regulations, the contract/BoQ and
the client policy (POC-P01, not yet provided). So rules are DATA: each gate
has a YAML rulepack whose entries cite their normative source, and each rule
points at a deterministic check implemented here. Editing/adding rules should
never require touching the pipeline.

A check returns ok=True/False, or None for "not applicable" (skipped, not
counted against the claim).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

import yaml

from app.domain.models import (
    ChangeOrderDoc,
    Claim,
    ClaimType,
    ContractKind,
    DetectedAttachment,
    Finding,
    GateRun,
    PenaltyTerm,
    RuleSource,
    Severity,
)
from app.services.validators import zatca_qr

RULEPACK_DIR = Path(__file__).parent / "rulepacks"


@dataclass
class CheckOutcome:
    ok: bool | None
    detail_en: str = ""
    detail_ar: str = ""
    evidence: dict = field(default_factory=dict)
    # A check whose failure modes differ in gravity can override the rulepack's
    # severity for this outcome (e.g. phase-2 QR: absent=warn, tampered=fail).
    severity_override: Severity | None = None


CheckFn = Callable[[Claim, dict], CheckOutcome]
CHECKS: dict[str, CheckFn] = {}


def check(name: str) -> Callable[[CheckFn], CheckFn]:
    def register(fn: CheckFn) -> CheckFn:
        CHECKS[name] = fn
        return fn

    return register


# --------------------------------------------------------------------------
# Intake checks
# --------------------------------------------------------------------------


@check("metadata_complete")
def metadata_complete(claim: Claim, params: dict) -> CheckOutcome:
    missing = [f for f in params.get("fields", []) if not getattr(claim, f, None)]
    return CheckOutcome(
        ok=not missing,
        detail_en=f"Missing vendor-entered fields: {', '.join(missing)}" if missing else "All claim metadata present.",
        detail_ar=f"حقول ناقصة: {', '.join(missing)}" if missing else "بيانات المطالبة مكتملة.",
        evidence={"missing": missing},
    )


def _bidi_variants(value: str) -> set[str]:
    """Reading-order variants of an identifier extracted from Arabic documents.

    OCR reads pixels in visual order, so a Latin identifier inside an RTL line
    comes out segment-reversed ('INV-2026-0117' -> '0117-2026-INV') even when
    the PDF text layer is correct. Deterministic normalization — never the
    LLM's job to 'fix' digits."""
    variants = {value}
    for sep in ("-", "/"):
        if sep in value:
            variants.add(sep.join(reversed(value.split(sep))))
    return variants


@check("invoice_no_matches")
def invoice_no_matches(claim: Claim, params: dict) -> CheckOutcome:
    inv = claim.documents.invoice
    if inv is None:
        return CheckOutcome(ok=False, detail_en="No invoice document on the claim.", detail_ar="لا توجد فاتورة مرفقة بالمطالبة.")
    exact = inv.invoice_no == claim.invoice_no
    normalized = not exact and claim.invoice_no in _bidi_variants(inv.invoice_no)
    ok = exact or normalized
    note = " (matched after RTL reading-order normalization)" if normalized else ""
    return CheckOutcome(
        ok=ok,
        detail_en=f"Claim says '{claim.invoice_no}', invoice document says '{inv.invoice_no}'.{note}",
        detail_ar=f"المطالبة: '{claim.invoice_no}'، الفاتورة: '{inv.invoice_no}'." + (" (تطابق بعد تصحيح اتجاه القراءة)" if normalized else ""),
        evidence={"claim": claim.invoice_no, "invoice": inv.invoice_no, "bidi_normalized": normalized},
    )


@check("vat_math")
def vat_math(claim: Claim, params: dict) -> CheckOutcome:
    expected = round(claim.claim_amount_base + claim.vat_amount, 2)
    ok = abs(expected - claim.claim_amount_total) <= 0.01
    return CheckOutcome(
        ok=ok,
        detail_en=f"base {claim.claim_amount_base:,.2f} + VAT {claim.vat_amount:,.2f} = {expected:,.2f}; claim total is {claim.claim_amount_total:,.2f}.",
        detail_ar=f"الأساس {claim.claim_amount_base:,.2f} + الضريبة {claim.vat_amount:,.2f} = {expected:,.2f}؛ إجمالي المطالبة {claim.claim_amount_total:,.2f}.",
        evidence={"expected": expected, "actual": claim.claim_amount_total},
    )


@check("qr_present")
def qr_present(claim: Claim, params: dict) -> CheckOutcome:
    inv = claim.documents.invoice
    if inv is not None and inv.vat_exempt:
        return CheckOutcome(ok=None, detail_en="VAT-exempt invoice — QR requirement not applied.", detail_ar="فاتورة معفاة من الضريبة — لا يُطبق شرط رمز الاستجابة.")
    ok = bool(inv and inv.qr_payload)
    return CheckOutcome(
        ok=ok,
        detail_en="Invoice carries a QR payload." if ok else "No QR code found on the invoice — not a compliant tax invoice.",
        detail_ar="الفاتورة تحمل رمز استجابة." if ok else "لا يوجد رمز استجابة على الفاتورة — ليست فاتورة ضريبية نظامية.",
    )


@check("qr_authentic")
def qr_authentic(claim: Claim, params: dict) -> CheckOutcome:
    inv = claim.documents.invoice
    if inv is None or not inv.qr_payload:
        return CheckOutcome(ok=None, detail_en="No QR to verify.", detail_ar="لا يوجد رمز للتحقق منه.")
    decoded = zatca_qr.decode_tlv(inv.qr_payload)
    if not decoded.valid_tlv:
        return CheckOutcome(
            ok=False,
            detail_en=f"QR payload is not valid ZATCA TLV ({decoded.error}).",
            detail_ar="محتوى رمز الاستجابة ليس بصيغة هيئة الزكاة والضريبة النظامية.",
            evidence={"error": decoded.error},
        )
    problems: list[str] = []
    f = decoded.fields
    if not zatca_qr.vat_number_ok(f.get("vat_number", "")):
        problems.append(f"VAT number '{f.get('vat_number', '')}' is not a valid 15-digit ZATCA number")
    if inv.seller_vat_number and f.get("vat_number") != inv.seller_vat_number:
        problems.append("QR VAT number differs from the invoice face")
    if not zatca_qr.amounts_match(f.get("total", ""), inv.total_with_vat):
        problems.append(f"QR total {f.get('total')} differs from invoice total {inv.total_with_vat:,.2f}")
    if not zatca_qr.amounts_match(f.get("vat", ""), inv.vat_amount):
        problems.append(f"QR VAT {f.get('vat')} differs from invoice VAT {inv.vat_amount:,.2f}")
    return CheckOutcome(
        ok=not problems,
        detail_en="; ".join(problems) if problems else "QR decodes and matches the invoice (seller VAT, totals).",
        detail_ar="رمز الاستجابة لا يطابق بيانات الفاتورة — يُشتبه بأنها فاتورة غير ضريبية." if problems else "رمز الاستجابة سليم ويطابق بيانات الفاتورة.",
        evidence={"qr_fields": f, "problems": problems},
    )


@check("qr_phase2")
def qr_phase2(claim: Claim, params: dict) -> CheckOutcome:
    """Tiered by design, NOT a strict requirement: phase-2 obligation arrives
    per-vendor by ZATCA integration wave, which a receiver cannot determine
    offline. Absent/pseudo material warns and routes to the Fatoora-app check;
    only well-formed cryptography that fails verification is a hard fail."""
    inv = claim.documents.invoice
    if inv is None or not inv.qr_payload:
        return CheckOutcome(ok=None, detail_en="No QR to assess.", detail_ar="لا يوجد رمز للتقييم.")
    result = zatca_qr.validate_phase2(inv.qr_payload)
    evidence = {"status": result.status, "problems": result.problems, "has_zatca_stamp": result.has_stamp}
    if result.notes:
        evidence["notes"] = result.notes
    if result.status == "valid":
        notes = [] if result.has_stamp else ["ZATCA stamp tag absent — attestation not confirmed"]
        notes += [n for n in result.notes if "secp256k1" in n]
        note = f" ({'; '.join(notes)})" if notes else ""
        return CheckOutcome(
            ok=True,
            detail_en=f"Phase-2 signature verifies over the invoice hash{note}.",
            detail_ar="التوقيع الرقمي للمرحلة الثانية صحيح ومطابق لبصمة الفاتورة.",
            evidence=evidence,
        )
    if result.status == "invalid_signature":
        return CheckOutcome(
            ok=False,
            severity_override=Severity.fail,
            detail_en="Phase-2 material is well-formed but the ECDSA signature does NOT verify — tampering indicator.",
            detail_ar="بيانات المرحلة الثانية سليمة الشكل لكن التوقيع الرقمي غير صحيح — مؤشر تلاعب.",
            evidence=evidence,
        )
    if result.status == "pseudo":
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en=(
                "QR carries imitation phase-2 tags that are not real cryptographic material "
                f"({'; '.join(result.problems)}). Confirm the invoice against ZATCA records via the Fatoora app."
            ),
            detail_ar="يحمل الرمز وسوماً تحاكي المرحلة الثانية دون مواد تشفير حقيقية — يُتحقق من الفاتورة عبر تطبيق فاتورة.",
            evidence=evidence,
        )
    return CheckOutcome(  # absent — clean phase-1
        ok=False,
        severity_override=Severity.warn,
        detail_en=(
            "Phase-1 QR only (no cryptographic attestation). Acceptable if the vendor is not yet in a "
            "ZATCA integration wave — confirm via the Fatoora app; acceptance policy pending POC-P01."
        ),
        detail_ar="رمز من المرحلة الأولى فقط دون توثيق تشفيري — يُتحقق عبر تطبيق فاتورة، وقبوله قرار سياسة معلق على POC-P01.",
        evidence=evidence,
    )


# --------------------------------------------------------------------------
# Change orders (أوامر التغيير) — the contract as amended
# --------------------------------------------------------------------------
# SDB's ask: a change order signed on the contract must be reflected on the
# COC (قيمة طلب التغيير / قيمة العقد النهائية) — the failure they fear is a
# COC created before the change was logged. With no D365 access the change
# order enters as an uploaded document; from it every ceiling and date check
# below runs on the AMENDED contract, and the COC's two printed fields are
# measured against it (three_way.coc_change_order).

_VAT = 1.15
_CO_TOL = 1.0  # SAR — rounding on printed values


@dataclass
class AmendedContract:
    """The contract as amended by the change orders filed with the claim.

    ``original`` is the ORIGINAL base value (D365's قيمة العقد الأساسية —
    ``Claim.contract_value`` keeps that meaning); ``value`` is the ceiling the
    progress-payment checks run on once the applied orders are added (0 =
    no contract value known). ``end_date`` is the latest extension among the
    applied orders ("" = none). ``already_included``: the reviewer typed the
    amended figure into the header (it equals the contract document's base +
    the change orders), so nothing is added twice."""

    original: float = 0.0
    value: float = 0.0
    end_date: str = ""
    # The header carried the VAT-inclusive figure (D365's قيمة التعميد, as the
    # COC restates it) and `original` is the contract document's base instead.
    header_with_vat: float = 0.0
    # The header value as the rules read it (the base above when the header
    # was VAT-inclusive) — what the evidence shows as "contract_value".
    header: float = 0.0
    applied: list[ChangeOrderDoc] = field(default_factory=list)  # amend the contract (matched or unverifiable)
    excluded: list[ChangeOrderDoc] = field(default_factory=list)  # reference another contract / PO
    unverifiable: list[ChangeOrderDoc] = field(default_factory=list)  # no reference on one side (applied, warned)
    unreadable: list[ChangeOrderDoc] = field(default_factory=list)  # no amount and no new end date (excluded, warned)
    already_included: bool = False

    @property
    def total_base(self) -> float:
        return round(sum(co.signed_base() for co in self.applied), 2)

    @property
    def total_with_vat(self) -> float:
        return round(sum(co.signed_with_vat() for co in self.applied), 2)

    @property
    def valued(self) -> list[ChangeOrderDoc]:
        """Applied orders that carry a value (an extension-only order does not)."""
        return [co for co in self.applied if co.base_value() > 0]

    @property
    def amends_value(self) -> bool:
        return bool(self.valued)

    @property
    def all(self) -> list[ChangeOrderDoc]:
        return self.applied + self.excluded + self.unreadable


def _ref_keys(*values: str) -> set[str]:
    """Identifier keys (punctuation / case / RTL reading order aside) of the
    printed references that name a contract."""
    out: set[str] = set()
    for v in values:
        for variant in _bidi_variants(v or ""):
            k = _ident_key(variant)
            if k:
                out.add(k)
    return out


def _claim_contract_refs(claim: Claim) -> set[str]:
    """What this claim's file says the contract is: the header's PO and
    project / contract numbers, the contract document's number, and the
    contract number the COC (a D365 print for this claim) restates."""
    contract, coc = claim.documents.contract, claim.documents.coc
    return _ref_keys(
        claim.po_no,
        claim.project_no,
        contract.contract_no if contract else "",
        coc.contract_no if coc else "",
    )


def change_order_status(co: ChangeOrderDoc, claim_refs: set[str]) -> str:
    """"matched" — names this contract / PO; "foreign" — names another one
    (excluded); "unreadable" — no value and no new end date could be read
    (excluded, verify the document); "unverifiable" — nothing to compare
    (the order or the claim carries no reference): applied, with a warning
    rather than an accusation."""
    refs = _ref_keys(co.contract_no, co.po_no)
    if refs and claim_refs and not (refs & claim_refs):
        return "foreign"
    if co.base_value() <= 0 and _parse_date(co.new_end_date) is None:
        return "unreadable"
    return "matched" if refs & claim_refs else "unverifiable"


def header_base(claim: Claim) -> tuple[float, float]:
    """The claim header's contract value as a PRE-VAT figure, and the
    VAT-inclusive figure the header actually carried (0 when it did not).

    The header field is defined as the base, but D365's قيمة التعميد is the
    VAT-inclusive contract value — the COC restates it as شامل الضريبة — and
    the reviewer types it as is (every client claim so far). When the header
    equals the contract document's printed VAT-inclusive figure, the base is
    the document's (derived at 15%), so the progress-payment ceiling and the
    penalty basis are not 15% too generous. Anything else is taken as typed."""
    v = claim.contract_value
    c = claim.documents.contract
    if (
        v > 0
        and c is not None
        and c.value_with_vat > 0
        and c.value_base > 0
        and abs(v - c.value_with_vat) <= 1.0
        and abs(v - c.value_base) > 1.0
    ):
        return c.value_base, v
    return v, 0.0


def amended_contract(claim: Claim) -> AmendedContract:
    """The one place the amended contract value / end date are computed.
    Change orders are de-duplicated by number (the same order uploaded twice
    counts once), classified against the claim's contract references, and
    the applied ones added to the header's ORIGINAL value — unless the
    reviewer already typed the amended value (double-count guard)."""
    header, header_with_vat = header_base(claim)
    am = AmendedContract(original=header, value=header, header_with_vat=header_with_vat, header=header)
    orders = claim.documents.change_orders
    if not orders:
        return am
    refs = _claim_contract_refs(claim)
    seen: set[str] = set()
    for co in orders:
        key = _ident_key(co.co_no)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        status = change_order_status(co, refs)
        if status == "foreign":
            am.excluded.append(co)
        elif status == "unreadable":
            am.unreadable.append(co)
        else:
            am.applied.append(co)
            if status == "unverifiable":
                am.unverifiable.append(co)
    ends = [d for d in (_parse_date(co.new_end_date) for co in am.applied) if d is not None]
    if ends:
        am.end_date = max(ends).isoformat()
    total = am.total_base
    contract = claim.documents.contract
    doc_base = contract.value_base if contract is not None else 0.0
    if am.amends_value and header > 0 and doc_base > 0 and abs(total) > _CO_TOL and abs(header - (doc_base + total)) <= _CO_TOL:
        # The header value already IS document base + change orders: the
        # reviewer typed the amended figure. Use it as such, never add again.
        am.already_included = True
        am.original = doc_base
        am.value = header
    elif header > 0:
        am.value = round(header + total, 2)
    return am


def _ceiling(claim: Claim) -> tuple[float, AmendedContract]:
    """The contract value the progress-payment checks measure against: the
    amended value once change orders with a value are applied, else the
    header's."""
    am = amended_contract(claim)
    return (am.value if am.amends_value else am.original), am


def _co_evidence(am: AmendedContract) -> dict:
    """The keys an amended check adds to its evidence — only when change
    orders with a value exist, so evidence without them is unchanged; plus
    the header's VAT-inclusive figure when the base was taken from the
    contract document instead."""
    out: dict = {}
    if am.header_with_vat > 0:
        out["header_contract_value_with_vat"] = am.header_with_vat
        out["contract_value_base"] = am.original
    if am.amends_value:
        out |= {"change_orders_total": am.total_base, "amended_contract_value": am.value if am.value > 0 else None}
    return out


def _co_numbers(orders: list[ChangeOrderDoc]) -> str:
    return ", ".join(co.co_no or "(unnumbered)" for co in orders)


def _co_numbers_ar(orders: list[ChangeOrderDoc]) -> str:
    return "، ".join(co.co_no or "(بدون رقم)" for co in orders)


def _amended_note(am: AmendedContract) -> tuple[str, str]:
    """(en, ar) sentence fragment naming the change orders applied — appended
    to the detail of every check that ran on the amended value."""
    if not am.amends_value:
        return "", ""
    if am.already_included:
        return (
            f" The contract value already includes change order(s) {_co_numbers(am.valued)} ({am.total_base:+,.2f}).",
            f" قيمة العقد تتضمن مسبقاً أمر/أوامر التغيير {_co_numbers_ar(am.valued)} ({am.total_base:+,.2f}).",
        )
    return (
        f" Contract value {am.original:,.2f} amended by change order(s) {_co_numbers(am.valued)} ({am.total_base:+,.2f}) to {am.value:,.2f}.",
        f" قيمة العقد {am.original:,.2f} معدّلة بأمر/أوامر التغيير {_co_numbers_ar(am.valued)} ({am.total_base:+,.2f}) إلى {am.value:,.2f}.",
    )


def _co_entry(co: ChangeOrderDoc, applied: bool) -> dict:
    """One evidence row per change order, in the vendor-file `_doc_entry`
    shape (document / file / page name the row; the UI turns the file and
    page into a locate button on the change-order document)."""
    return {
        "document": "change_order",
        "file": co.source_file,
        "page": co.page,
        "co_no": co.co_no,
        "co_date": co.co_date,
        "direction": co.direction,
        "amount_base": co.amount_base,
        "amount_with_vat": co.amount_with_vat,
        "new_contract_value_with_vat": co.new_contract_value_with_vat,
        "new_end_date": co.new_end_date,
        "applied": applied,
    }


def _co_describe(co: ChangeOrderDoc) -> tuple[str, str]:
    """"CO-01 (increase +62,000.00 excl. VAT)" / Arabic — the order named the
    way the finding text refers to it."""
    no_en, no_ar = co.co_no or "(unnumbered)", co.co_no or "(بدون رقم)"
    if co.base_value() > 0:
        kind_en = "decrease" if co.direction == "decrease" else "increase"
        kind_ar = "تخفيض" if co.direction == "decrease" else "زيادة"
        return (
            f"{no_en} ({kind_en} {co.signed_base():+,.2f} excl. VAT)",
            f"{no_ar} ({kind_ar} {co.signed_base():+,.2f} بدون الضريبة)",
        )
    if co.new_end_date:
        return f"{no_en} (extension to {co.new_end_date})", f"{no_ar} (تمديد حتى {co.new_end_date})"
    return f"{no_en} (value not read)", f"{no_ar} (لم تُقرأ القيمة)"


@check("change_order_amends_contract")
def change_order_amends_contract(claim: Claim, params: dict) -> CheckOutcome:
    """Every change order filed must reference THIS contract (contract or PO
    number as the claim / contract document / COC names it) and carry a
    readable value or extension. A foreign one is excluded from the amended
    value and fails; an unreadable one is excluded and warns; one that cannot
    be tied either way is applied and warns."""
    am = amended_contract(claim)
    if not am.all:
        return CheckOutcome(ok=None, detail_en="No change order filed.", detail_ar="لا يوجد أمر تغيير مرفق.")
    rows = [_co_entry(co, co in am.applied) for co in am.all]
    evidence: dict = {"change_orders": rows, **_co_evidence(am)}
    if am.end_date:
        evidence["amended_end_date"] = am.end_date
    problems_en: list[str] = []
    problems_ar: list[str] = []
    refs_en = ", ".join(v for v in (claim.po_no, claim.project_no) if v) or "—"
    for co in am.excluded:
        en, ar = _co_describe(co)
        cited = " / ".join(v for v in (co.contract_no, co.po_no) if v)
        problems_en.append(f"{en} references {cited}, not this contract ({refs_en}) — excluded")
        problems_ar.append(f"{ar} يشير إلى {cited} وليس إلى هذا العقد ({refs_en}) — مستبعد")
    for co in am.unreadable:
        en, ar = _co_describe(co)
        problems_en.append(f"{en}: no value or new end date could be read — verify the document; excluded")
        problems_ar.append(f"{ar}: لم تُقرأ قيمة أو تاريخ نهاية جديد — تُراجع الوثيقة؛ مستبعد")
    for co in am.unverifiable:
        en, ar = _co_describe(co)
        problems_en.append(f"{en}: neither the order nor the claim names a contract / PO number to tie them — applied, verify it belongs to this contract")
        problems_ar.append(f"{ar}: لا يحمل الأمر ولا المطالبة رقم عقد / أمر شراء للربط بينهما — طُبّق، ويُتحقق من انتمائه لهذا العقد")
    applied_en = ", ".join(_co_describe(co)[0] for co in am.applied)
    applied_ar = "، ".join(_co_describe(co)[1] for co in am.applied)
    summary_en = (
        f"Applied to the contract: {applied_en}." if am.applied else "No change order could be applied."
    ) + (_amended_note(am)[0] if am.applied else "")
    summary_ar = (
        f"طُبّق على العقد: {applied_ar}." if am.applied else "لم يُطبَّق أي أمر تغيير."
    ) + (_amended_note(am)[1] if am.applied else "")
    if am.end_date:
        summary_en += f" Contract end extended to {am.end_date}."
        summary_ar += f" مُدِّدت نهاية العقد حتى {am.end_date}."
    if am.excluded:
        return CheckOutcome(
            ok=False,
            detail_en="; ".join(problems_en) + ". " + summary_en,
            detail_ar="؛ ".join(problems_ar) + ". " + summary_ar,
            evidence=evidence,
        )
    if problems_en:
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en="; ".join(problems_en) + ". " + summary_en,
            detail_ar="؛ ".join(problems_ar) + ". " + summary_ar,
            evidence=evidence,
        )
    return CheckOutcome(ok=True, detail_en=summary_en, detail_ar=summary_ar, evidence=evidence)


@check("change_order_within_limits")
def change_order_within_limits(claim: Claim, params: dict) -> CheckOutcome:
    """Increases beyond 10% and decreases beyond 20% of the ORIGINAL contract
    value exceed what the procurement law allows a contracting authority to
    order — a warning to the reviewer, the orders still apply. Also carries
    the double-count warning: the header value already includes them."""
    am = amended_contract(claim)
    if not am.amends_value:
        return CheckOutcome(ok=None, detail_en="No change order with a value applied.", detail_ar="لا يوجد أمر تغيير ذو قيمة مطبّق.")
    increases = round(sum(co.base_value() for co in am.valued if co.direction != "decrease"), 2)
    decreases = round(sum(co.base_value() for co in am.valued if co.direction == "decrease"), 2)
    up_pct = float(params.get("increase_percent", 10.0))
    down_pct = float(params.get("decrease_percent", 20.0))
    evidence: dict = {
        "contract_value": am.original,
        "increases_total": increases,
        "decreases_total": decreases,
        "amended_contract_value": am.value if am.value > 0 else None,
        "already_included": am.already_included,
    }
    if am.original <= 0:
        return CheckOutcome(
            ok=None,
            detail_en="No original contract value to measure the change orders against.",
            detail_ar="لا توجد قيمة عقد أصلية لقياس أوامر التغيير عليها.",
            evidence=evidence,
        )
    up_limit = round(am.original * up_pct / 100.0, 2)
    down_limit = round(am.original * down_pct / 100.0, 2)
    evidence["increase_limit"] = up_limit
    evidence["decrease_limit"] = down_limit
    problems_en: list[str] = []
    problems_ar: list[str] = []
    if increases > up_limit + _CO_TOL:
        problems_en.append(f"increases total {increases:,.2f} exceed {up_pct:g}% of the original contract value ({up_limit:,.2f})")
        problems_ar.append(f"إجمالي الزيادات {increases:,.2f} يتجاوز {up_pct:g}٪ من قيمة العقد الأصلية ({up_limit:,.2f})")
    if decreases > down_limit + _CO_TOL:
        problems_en.append(f"decreases total {decreases:,.2f} exceed {down_pct:g}% of the original contract value ({down_limit:,.2f})")
        problems_ar.append(f"إجمالي التخفيضات {decreases:,.2f} يتجاوز {down_pct:g}٪ من قيمة العقد الأصلية ({down_limit:,.2f})")
    if am.already_included:
        problems_en.append(
            f"the contract value on the claim ({claim.contract_value:,.2f}) already includes the change orders "
            f"(contract document {am.original:,.2f} {am.total_base:+,.2f}) — the ceiling is not doubled"
        )
        problems_ar.append(
            f"قيمة العقد في المطالبة ({claim.contract_value:,.2f}) تتضمن مسبقاً أوامر التغيير "
            f"(مستند العقد {am.original:,.2f} {am.total_base:+,.2f}) — لن يُحتسب السقف مرتين"
        )
    ok = not problems_en
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"Change orders on the original value {am.original:,.2f}: increases {increases:,.2f} (limit {up_limit:,.2f}), decreases {decreases:,.2f} (limit {down_limit:,.2f}) — within the statutory limits."
            if ok
            else "; ".join(problems_en).capitalize() + "."
        ),
        detail_ar=(
            f"أوامر التغيير على القيمة الأصلية {am.original:,.2f}: زيادات {increases:,.2f} (الحد {up_limit:,.2f})، تخفيضات {decreases:,.2f} (الحد {down_limit:,.2f}) — ضمن الحدود النظامية."
            if ok
            else "؛ ".join(problems_ar) + "."
        ),
        evidence=evidence,
    )


# --------------------------------------------------------------------------
# BoQ / contract checks
# --------------------------------------------------------------------------


@check("boq_lines_match")
def boq_lines_match(claim: Claim, params: dict) -> CheckOutcome:
    inv = claim.documents.invoice
    boq = {line.item_code: line for line in claim.documents.boq}
    if inv is None or not inv.lines:
        return CheckOutcome(ok=None, detail_en="No invoice lines to match.", detail_ar="لا توجد بنود فاتورة للمطابقة.")
    from app.domain.models import is_deduction_line

    mismatches: list[dict] = []
    deductions: list[dict] = []
    for line in inv.lines:
        if is_deduction_line(line):
            # استقطاع الدفعة المقدمة / retention: a payment adjustment, not a
            # BoQ item — its printed serial number is no BoQ code even when
            # it coincides with one (fielded on VRM-900005).
            deductions.append({"item": line.item_code, "description": line.description_ar, "amount": line.amount})
            continue
        ref = boq.get(line.item_code)
        if ref is None:
            mismatches.append({"item": line.item_code, "issue": "not in BoQ"})
        elif abs(ref.unit_price - line.unit_price) > 0.01:
            mismatches.append({"item": line.item_code, "issue": "unit price", "boq": ref.unit_price, "invoice": line.unit_price})
    matched = len(inv.lines) - len(deductions)
    note_en = f" {len(deductions)} deduction line(s) (advance-payment recovery) matched to no BoQ item by design." if deductions else ""
    note_ar = f" {len(deductions)} بند استقطاع (استرداد دفعة مقدمة) لا يُطابق بنود الجدول بطبيعته." if deductions else ""
    return CheckOutcome(
        ok=not mismatches,
        detail_en=(f"{len(mismatches)} invoice line(s) deviate from the BoQ." if mismatches else f"All {matched} invoice line(s) match the BoQ.") + note_en,
        detail_ar=(f"{len(mismatches)} بند/بنود لا تطابق جدول الكميات." if mismatches else "جميع بنود الفاتورة مطابقة لجدول الكميات.") + note_ar,
        evidence={"mismatches": mismatches, **({"deductions": deductions} if deductions else {})},
    )


@check("cumulative_within_contract")
def cumulative_within_contract(claim: Claim, params: dict) -> CheckOutcome:
    # Like-for-like basis: BoQ prices, the contract value, and the disbursement
    # history are all VAT-exclusive, so the claim's BASE amount is what counts
    # against the ceiling. (Whether client contracts state the ceiling incl. or
    # excl. VAT is a POC-P01 question — this is the BoQ-consistent default.)
    cumulative = round(claim.cumulative_prior + claim.claim_amount_base, 2)
    ceiling, am = _ceiling(claim)
    note_en, note_ar = _amended_note(am)
    if ceiling <= 0:
        # A zero header value means "not provided", not "the contract is worth
        # nothing" — failing against a fabricated ceiling would overstate what
        # the agent knows. Warn and route to the reviewer instead.
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en=f"No contract value on the claim header — the {cumulative:,.2f} cumulative claims (excl. VAT) cannot be assessed against a ceiling.",
            detail_ar=f"لا توجد قيمة عقد في بيانات المطالبة — يتعذر التحقق من إجمالي المطالبات {cumulative:,.2f} (بدون الضريبة) مقابل سقف العقد.",
            evidence={"cumulative_base": cumulative, "contract_value": None, **_co_evidence(am)},
        )
    remaining = round(ceiling - cumulative, 2)
    ok = cumulative <= ceiling + 0.01
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"Cumulative claimed (excl. VAT) {cumulative:,.2f} is within the contract value {ceiling:,.2f} — the claim passes, with {remaining:,.2f} of the contract remaining."
            if ok
            else f"Cumulative claimed (excl. VAT) {cumulative:,.2f} exceeds the contract value {ceiling:,.2f} by {-remaining:,.2f}."
        )
        + note_en,
        detail_ar=(
            f"إجمالي المطالبات (بدون الضريبة) {cumulative:,.2f} ضمن قيمة العقد {ceiling:,.2f} — المطالبة مقبولة ويتبقى {remaining:,.2f} من قيمة العقد."
            if ok
            else f"إجمالي المطالبات (بدون الضريبة) {cumulative:,.2f} يتجاوز قيمة العقد {ceiling:,.2f} بمقدار {-remaining:,.2f}."
        )
        + note_ar,
        evidence={"cumulative_base": cumulative, "contract_value": am.header, "remaining": remaining, **_co_evidence(am)},
    )


@check("payment_not_already_disbursed")
def payment_not_already_disbursed(claim: Claim, params: dict) -> CheckOutcome:
    # Prior payments on a contract are numbered 1..prior_payment_count, so a
    # claim reusing a number in that range asks to pay the same دفعة twice —
    # a verbatim rejection reason in the client's claims screen ("رقم الدفعة
    # تم صرفها مسبقاً"), stated as such rather than as a sequence slip.
    if claim.payment_no < 1:
        return CheckOutcome(ok=None, detail_en="No payment number on the claim.", detail_ar="لا يوجد رقم دفعة في المطالبة.")
    duplicate = claim.payment_no <= claim.prior_payment_count
    return CheckOutcome(
        ok=not duplicate,
        detail_en=(
            f"Payment no. {claim.payment_no} was already disbursed — {claim.prior_payment_count} payment(s) are on record for this contract."
            if duplicate
            else f"Payment no. {claim.payment_no} has not been disbursed before ({claim.prior_payment_count} prior payment(s))."
        ),
        detail_ar=(
            f"رقم الدفعة {claim.payment_no} تم صرفها مسبقاً — عدد الدفعات المصروفة على هذا العقد {claim.prior_payment_count}."
            if duplicate
            else f"رقم الدفعة {claim.payment_no} لم يُصرف مسبقاً ({claim.prior_payment_count} دفعة/دفعات سابقة)."
        ),
        evidence={"payment_no": claim.payment_no, "prior_payment_count": claim.prior_payment_count},
    )


@check("payment_sequence")
def payment_sequence(claim: Claim, params: dict) -> CheckOutcome:
    if 1 <= claim.payment_no <= claim.prior_payment_count:
        # Reusing an already-disbursed number is the stronger duplicate finding
        # (payment_not_already_disbursed) — don't double-report it as a slip.
        return CheckOutcome(ok=None, detail_en="Covered by the duplicate-disbursement check.", detail_ar="مشمول بفحص تكرار الصرف.")
    expected = claim.prior_payment_count + 1
    ok = claim.payment_no == expected
    return CheckOutcome(
        ok=ok,
        detail_en=f"Payment no. {claim.payment_no}; expected {expected} after {claim.prior_payment_count} prior payment(s).",
        detail_ar=f"رقم الدفعة {claim.payment_no}؛ المتوقع {expected} بعد {claim.prior_payment_count} دفعة/دفعات سابقة.",
        evidence={"payment_no": claim.payment_no, "expected": expected},
    )


@check("claim_type_consistent")
def claim_type_consistent(claim: Claim, params: dict) -> CheckOutcome:
    """نوع المستخلص must agree with the payment history — reviewers reject for
    this verbatim ('تعديل نوع المستخلص لدوري'). Exact final settlement math is
    the separate final_claim_closes_contract check."""
    ceiling, am = _ceiling(claim)
    note_en, note_ar = _amended_note(am)
    if claim.claim_type is ClaimType.final:
        if ceiling <= 0:
            return CheckOutcome(
                ok=None,
                detail_en="No contract value — whether this is really the final claim cannot be judged.",
                detail_ar="لا توجد قيمة عقد — يتعذر الحكم على كون المطالبة نهائية.",
            )
        shortfall = round(ceiling - claim.cumulative_prior - claim.claim_amount_base, 2)
        if shortfall > 0.01:
            return CheckOutcome(
                ok=False,
                detail_en=(
                    f"Claim is typed 'final' but {shortfall:,.2f} of the contract value would remain unclaimed after it — "
                    "per the disbursement record this is not the final claim; change the claim type to 'periodic'."
                )
                + note_en,
                detail_ar=(
                    f"نوع المستخلص 'نهائي' بينما يتبقى {shortfall:,.2f} من قيمة العقد بعد هذه المطالبة — "
                    "وفق سجل الصرف ليست هذه الدفعة النهائية؛ يجب تعديل نوع المستخلص لدوري."
                )
                + note_ar,
                evidence={"claim_type": claim.claim_type.value, "remaining_after_claim": shortfall, "contract_value": am.header, **_co_evidence(am)},
            )
        return CheckOutcome(
            ok=True,
            detail_en="Final claim type is consistent — the contract value is fully consumed." + note_en,
            detail_ar="نوع المستخلص النهائي متسق — قيمة العقد مستنفدة بالكامل." + note_ar,
            evidence={"claim_type": claim.claim_type.value, "contract_value": am.header, **_co_evidence(am)},
        )
    if claim.claim_type is ClaimType.first and claim.prior_payment_count > 0:
        return CheckOutcome(
            ok=False,
            detail_en=(
                f"Claim is typed 'first payment' but {claim.prior_payment_count} payment(s) were already disbursed on this contract — the type should be 'periodic'."
            ),
            detail_ar=f"نوع المستخلص 'دفعة أولى' رغم صرف {claim.prior_payment_count} دفعة/دفعات سابقة على هذا العقد — يجب تعديل نوع المستخلص لدوري.",
            evidence={"claim_type": claim.claim_type.value, "prior_payment_count": claim.prior_payment_count},
        )
    remaining = round(ceiling - claim.cumulative_prior - claim.claim_amount_base, 2)
    # Exact closure only: an overshoot is cumulative_within_contract's failure,
    # not a typing problem.
    if ceiling > 0 and abs(remaining) <= 0.01:
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en=(
                f"This claim consumes the full remaining contract value but is typed '{claim.claim_type.value}' — expected a final claim (مستخلص نهائي)."
            )
            + note_en,
            detail_ar="هذه المطالبة تستنفد كامل قيمة العقد المتبقية لكن نوعها ليس نهائياً — يُتوقع مستخلص نهائي." + note_ar,
            evidence={"claim_type": claim.claim_type.value, "remaining_after_claim": remaining, "contract_value": am.header, **_co_evidence(am)},
        )
    return CheckOutcome(
        ok=True,
        detail_en=f"Claim type '{claim.claim_type.value}' is consistent with the payment history.",
        detail_ar="نوع المستخلص متسق مع سجل الدفعات.",
        evidence={"claim_type": claim.claim_type.value, "prior_payment_count": claim.prior_payment_count},
    )


@check("final_claim_closes_contract")
def final_claim_closes_contract(claim: Claim, params: dict) -> CheckOutcome:
    if claim.claim_type is not ClaimType.final:
        return CheckOutcome(ok=None, detail_en="Not a final claim.", detail_ar="ليست دفعة نهائية.")
    cumulative = round(claim.cumulative_prior + claim.claim_amount_base, 2)
    ceiling, am = _ceiling(claim)
    note_en, note_ar = _amended_note(am)
    if ceiling <= 0:
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en="No contract value on the claim header — final settlement cannot be verified.",
            detail_ar="لا توجد قيمة عقد في بيانات المطالبة — يتعذر التحقق من الإقفال النهائي للعقد.",
            evidence={"cumulative_base": cumulative, "contract_value": None, **_co_evidence(am)},
        )
    difference = round(cumulative - ceiling, 2)
    if difference < -0.01:
        # A shortfall means it's not really the final claim — that's
        # claim_type_consistent's finding ('change the type to periodic').
        return CheckOutcome(ok=None, detail_en="Covered by the claim-type check.", detail_ar="مشمول بفحص نوع المستخلص.")
    ok = abs(difference) <= 0.01
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"Final claim: cumulative (excl. VAT) {cumulative:,.2f} equals the contract value — the contract closes out fully."
            if ok
            else f"Final claim: cumulative (excl. VAT) {cumulative:,.2f} should equal contract value {ceiling:,.2f} (difference {difference:+,.2f})."
        )
        + note_en,
        detail_ar=(
            f"دفعة نهائية: الإجمالي (بدون الضريبة) {cumulative:,.2f} يساوي قيمة العقد — العقد مُقفل بالكامل."
            if ok
            else f"دفعة نهائية: الإجمالي (بدون الضريبة) {cumulative:,.2f} يجب أن يساوي قيمة العقد {ceiling:,.2f} (الفارق {difference:+,.2f})."
        )
        + note_ar,
        evidence={"cumulative_base": cumulative, "contract_value": am.header, "difference": difference, **_co_evidence(am)},
    )


# --------------------------------------------------------------------------
# Three-way match checks (contract/BoQ ↔ ERP product receipt ↔ invoice)
# --------------------------------------------------------------------------

_QTY_TOL = 1e-6


@check("acceptance_present")
def acceptance_present(claim: Claim, params: dict) -> CheckOutcome:
    """One acceptance document per contract kind: the goods receipt for goods,
    the Certificate of Completion for works. The ERP product receipt posting
    is a cross-check when it exists, never a second acceptance."""
    if claim.contract_kind is ContractKind.goods:
        rec = claim.documents.receipt
        if rec is None:
            return CheckOutcome(
                ok=False,
                detail_en="Goods contract: no goods receipt (إيصال الاستلام) on the claim — acceptance of the delivery is not evidenced; the three-way match cannot be completed.",
                detail_ar="عقد توريد: لا يوجد إيصال استلام للبضاعة على المطالبة — الاستلام غير مُثبت ولا يمكن إتمام المطابقة الثلاثية.",
            )
        return CheckOutcome(
            ok=True,
            detail_en=f"Goods receipt {rec.receipt_no or '(unnumbered)'} dated {rec.receipt_date or '—'} with {len(rec.lines)} line(s) evidences acceptance.",
            detail_ar=f"إيصال الاستلام {rec.receipt_no or '(بدون رقم)'} بتاريخ {rec.receipt_date or '—'} ويتضمن {len(rec.lines)} بند/بنود يُثبت الاستلام.",
            evidence={"receipt_no": rec.receipt_no, "receipt_date": rec.receipt_date},
        )
    coc = claim.documents.coc
    if coc is None:
        return CheckOutcome(
            ok=False,
            detail_en="Works contract: no Certificate of Completion (محضر الإنجاز) on the claim — acceptance of the works is not evidenced.",
            detail_ar="عقد أعمال: لا يوجد محضر إنجاز على المطالبة — استلام الأعمال غير مُثبت.",
        )
    return CheckOutcome(
        ok=True,
        detail_en=f"Certificate of Completion {coc.coc_no or '(unnumbered)'} dated {coc.coc_date or '—'} evidences acceptance of the works.",
        detail_ar=f"محضر الإنجاز {coc.coc_no or '(بدون رقم)'} بتاريخ {coc.coc_date or '—'} يُثبت استلام الأعمال.",
        evidence={"coc_no": coc.coc_no, "coc_date": coc.coc_date},
    )


@check("billed_vs_received")
def billed_vs_received(claim: Claim, params: dict) -> CheckOutcome:
    inv, rec = claim.documents.invoice, claim.documents.receipt
    if rec is None or inv is None or not inv.lines:
        return CheckOutcome(ok=None, detail_en="No receipt/invoice lines to reconcile.", detail_ar="لا توجد بنود للمطابقة.")
    received = {line.item_code: line.quantity for line in rec.lines}
    boq = {line.item_code: line for line in claim.documents.boq}
    rows: list[dict] = []
    over: list[str] = []
    for line in inv.lines:
        got = received.get(line.item_code, 0.0)
        row = {"item": line.item_code, "billed": line.quantity, "received": got}
        if line.item_code in boq:
            row["boq_qty"] = boq[line.item_code].quantity
        rows.append(row)
        if line.quantity > got + _QTY_TOL:
            over.append(f"{line.item_code}: billed {line.quantity:g} vs received {got:g}")
    return CheckOutcome(
        ok=not over,
        detail_en="Billed beyond the receipt — " + "; ".join(over) if over else f"All {len(inv.lines)} invoice line(s) billed within the received quantities.",
        detail_ar="فوترة تتجاوز الكميات المستلمة — " + "؛ ".join(over) if over else "جميع بنود الفاتورة ضمن الكميات المستلمة.",
        evidence={"lines": rows},
    )


@check("received_within_boq")
def received_within_boq(claim: Claim, params: dict) -> CheckOutcome:
    rec = claim.documents.receipt
    boq = {line.item_code: line for line in claim.documents.boq}
    if rec is None or not boq:
        return CheckOutcome(ok=None, detail_en="No receipt/BoQ to compare.", detail_ar="لا يوجد إيصال أو جدول كميات للمقارنة.")
    issues: list[str] = []
    for line in rec.lines:
        ref = boq.get(line.item_code)
        if ref is None:
            issues.append(f"{line.item_code}: received item not in the BoQ")
        elif line.quantity > ref.quantity + _QTY_TOL:
            issues.append(f"{line.item_code}: received {line.quantity:g} vs BoQ {ref.quantity:g}")
    return CheckOutcome(
        ok=not issues,
        detail_en="; ".join(issues) if issues else "All received quantities stay within the contracted BoQ.",
        detail_ar="؛ ".join(issues) if issues else "جميع الكميات المستلمة ضمن كميات جدول الكميات التعاقدية.",
        evidence={"issues": issues},
    )


@check("claimed_within_certified_value")
def claimed_within_certified_value(claim: Claim, params: dict) -> CheckOutcome:
    rec = claim.documents.receipt
    boq = {line.item_code: line for line in claim.documents.boq}
    if rec is None or not boq:
        return CheckOutcome(ok=None, detail_en="No receipt/BoQ to value.", detail_ar="لا يوجد إيصال أو جدول كميات للتقييم.")
    certified = round(sum(line.quantity * boq[line.item_code].unit_price for line in rec.lines if line.item_code in boq), 2)
    ok = claim.claim_amount_base <= certified + 0.01
    return CheckOutcome(
        ok=ok,
        detail_en=f"Claimed (excl. VAT) {claim.claim_amount_base:,.2f} vs value of received work at BoQ prices {certified:,.2f}.",
        detail_ar=f"المطالبة (بدون الضريبة) {claim.claim_amount_base:,.2f} مقابل قيمة الأعمال المستلمة بأسعار الجدول {certified:,.2f}.",
        evidence={"claimed_base": claim.claim_amount_base, "certified_value": certified},
    )


# --------------------------------------------------------------------------
# COC consistency checks
# --------------------------------------------------------------------------


@check("coc_amount_matches_claim")
def coc_amount_matches_claim(claim: Claim, params: dict) -> CheckOutcome:
    coc = claim.documents.coc
    if coc is None:
        return CheckOutcome(ok=None, detail_en="No COC generated yet.", detail_ar="لم يصدر محضر الإنجاز بعد.")
    ok = abs(coc.claim_amount - claim.claim_amount_total) <= 0.01
    return CheckOutcome(
        ok=ok,
        detail_en=f"COC amount {coc.claim_amount:,.2f} vs claim total {claim.claim_amount_total:,.2f}.",
        detail_ar=f"مبلغ المحضر {coc.claim_amount:,.2f} مقابل إجمالي المطالبة {claim.claim_amount_total:,.2f}.",
        evidence={"coc": coc.claim_amount, "claim": claim.claim_amount_total},
    )


def _ident_key(value: str) -> str:
    """Identifier comparison form: case, spacing and punctuation aside
    ("INV/2026/00070" = "INV-2026-00070" = "inv 2026 00070")."""
    return re.sub(r"[^0-9A-Za-z\u0600-\u06FF]+", "", (value or "").translate(_AR_DIGITS_RULES)).upper()


_AR_DIGITS_RULES = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_NO_COC = CheckOutcome(ok=None, detail_en="No COC generated yet.", detail_ar="لم يصدر محضر الإنجاز بعد.")


@check("coc_invoice_ref_matches")
def coc_invoice_ref_matches(claim: Claim, params: dict) -> CheckOutcome:
    """The COC names the invoice / financial claim it certifies (رقم المطالبة
    المالية) — it must be THIS claim's invoice, not an earlier payment's."""
    coc, inv = claim.documents.coc, claim.documents.invoice
    if coc is None:
        return _NO_COC
    if not coc.invoice_ref:
        return CheckOutcome(ok=None, detail_en="The COC does not print an invoice / claim reference.", detail_ar="لا يطبع المحضر رقم المطالبة المالية.")
    expected = inv.invoice_no if inv is not None and inv.invoice_no else claim.invoice_no
    where_en, where_ar = ("invoice", "الفاتورة") if inv is not None and inv.invoice_no else ("claim form", "نموذج المطالبة")
    ok = _ident_key(coc.invoice_ref) == _ident_key(expected) or _ident_key(coc.invoice_ref) in {_ident_key(v) for v in _bidi_variants(expected)}
    return CheckOutcome(
        ok=ok,
        detail_en=f"COC certifies claim '{coc.invoice_ref}'; the {where_en} says '{expected}'." + ("" if ok else " The COC was issued for a different invoice."),
        detail_ar=f"المحضر صادر للمطالبة '{coc.invoice_ref}'؛ {where_ar}: '{expected}'." + ("" if ok else " المحضر صادر لفاتورة أخرى."),
        evidence={"coc_ref": coc.invoice_ref, "invoice": expected},
    )


@check("coc_amounts_match_invoice")
def coc_amounts_match_invoice(claim: Claim, params: dict) -> CheckOutcome:
    """The COC restates the claim as net + VAT (قيمة المطالبة الحالية /
    مبلغ الضريبة); both must equal the invoice's, not only the total."""
    coc, inv = claim.documents.coc, claim.documents.invoice
    if coc is None:
        return _NO_COC
    if inv is None or (coc.claim_net <= 0 and coc.vat_amount <= 0):
        return CheckOutcome(ok=None, detail_en="No invoice, or the COC prints only the total.", detail_ar="لا توجد فاتورة، أو المحضر يطبع الإجمالي فقط.")
    inv_net = round(inv.total_with_vat - inv.vat_amount, 2)
    off = []
    if coc.claim_net > 0 and abs(coc.claim_net - inv_net) > 0.01:
        off.append(("net (excl. VAT)", "المبلغ قبل الضريبة"))
    if coc.vat_amount > 0 and abs(coc.vat_amount - inv.vat_amount) > 0.01:
        off.append(("VAT", "الضريبة"))
    ok = not off
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"COC net {coc.claim_net:,.2f} / VAT {coc.vat_amount:,.2f} vs invoice net {inv_net:,.2f} / VAT {inv.vat_amount:,.2f}."
            + ("" if ok else " Differs on: " + ", ".join(e for e, _ in off) + ".")
        ),
        detail_ar=(
            f"المحضر: {coc.claim_net:,.2f} قبل الضريبة / ضريبة {coc.vat_amount:,.2f} مقابل الفاتورة: {inv_net:,.2f} / {inv.vat_amount:,.2f}."
            + ("" if ok else " اختلاف في: " + "، ".join(a for _, a in off) + ".")
        ),
        evidence={"coc_net": coc.claim_net, "invoice_net": inv_net, "coc_vat": coc.vat_amount, "invoice_vat": inv.vat_amount},
    )


@check("coc_payment_matches_claim")
def coc_payment_matches_claim(claim: Claim, params: dict) -> CheckOutcome:
    """The payment ordinal (ترتيب الدفعة) and claim type (نوع المستخلص) the
    COC prints must be the ones on the claim — a COC certifying "the fifth
    payment, periodic" attached to a final claim no. 6 is a re-used COC."""
    coc = claim.documents.coc
    if coc is None:
        return _NO_COC
    if coc.payment_no < 1 and not coc.claim_type:
        return CheckOutcome(ok=None, detail_en="The COC prints neither a payment ordinal nor a claim type.", detail_ar="لا يطبع المحضر ترتيب الدفعة ولا نوع المستخلص.")
    off = []
    if coc.payment_no >= 1 and claim.payment_no >= 1 and coc.payment_no != claim.payment_no:
        off.append((f"payment no. {coc.payment_no} vs {claim.payment_no}", f"رقم الدفعة {coc.payment_no} مقابل {claim.payment_no}"))
    if coc.claim_type and coc.claim_type != claim.claim_type.value:
        off.append((f"type '{coc.claim_type}' vs '{claim.claim_type.value}'", f"النوع '{coc.claim_type}' مقابل '{claim.claim_type.value}'"))
    ok = not off
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"COC: payment no. {coc.payment_no or '—'}, type {coc.claim_type or '—'}; claim: payment no. {claim.payment_no or '—'}, type {claim.claim_type.value}."
            + ("" if ok else " Mismatch — " + "; ".join(e for e, _ in off) + ".")
        ),
        detail_ar=(
            f"المحضر: الدفعة {coc.payment_no or '—'}، النوع {coc.claim_type or '—'}؛ المطالبة: الدفعة {claim.payment_no or '—'}، النوع {claim.claim_type.value}."
            + ("" if ok else " عدم تطابق — " + "؛ ".join(a for _, a in off) + ".")
        ),
        evidence={"coc_payment": coc.payment_no, "claim_payment_no": claim.payment_no, "coc_claim_type": coc.claim_type, "claim_type": claim.claim_type.value},
    )


@check("coc_contract_value_matches")
def coc_contract_value_matches(claim: Claim, params: dict) -> CheckOutcome:
    """قيمة التعميد / العقد (شامل الضريبة) on the COC vs the contract
    (its printed incl-VAT value, else the claim header's base value + 15%)."""
    coc = claim.documents.coc
    if coc is None:
        return _NO_COC
    if coc.contract_value_with_vat <= 0:
        return CheckOutcome(ok=None, detail_en="The COC does not print the contract value.", detail_ar="لا يطبع المحضر قيمة العقد.")
    am = amended_contract(claim)
    expected, src_en, src_ar = _original_with_vat(claim, am)
    if expected <= 0:
        return CheckOutcome(ok=None, detail_en="No contract value to compare against.", detail_ar="لا توجد قيمة عقد للمقارنة.")
    evidence: dict = {"coc_value_with_vat": coc.contract_value_with_vat, "contract_value_with_vat": expected}
    ok = abs(coc.contract_value_with_vat - expected) <= 1.0
    if not am.amends_value:
        return CheckOutcome(
            ok=ok,
            detail_en=f"COC contract value {coc.contract_value_with_vat:,.2f} vs {expected:,.2f} per the {src_en}.",
            detail_ar=f"قيمة العقد في المحضر {coc.contract_value_with_vat:,.2f} مقابل {expected:,.2f} وفق {src_ar}.",
            evidence=evidence,
        )
    # With change orders the D365 print may restate the ORIGINAL contract
    # value here (its final value is the separate قيمة العقد النهائية field,
    # checked by coc_change_order) or the amended one — either is the
    # contract's value; which one the report prints is a client question.
    amended = round(expected + am.total_with_vat, 2)
    evidence["change_orders_total_with_vat"] = am.total_with_vat
    evidence["amended_contract_value_with_vat"] = amended
    matches_amended = abs(coc.contract_value_with_vat - amended) <= 1.0
    nos, nos_ar = _co_numbers(am.valued), _co_numbers_ar(am.valued)
    return CheckOutcome(
        ok=ok or matches_amended,
        detail_en=(
            f"COC contract value {coc.contract_value_with_vat:,.2f} vs {expected:,.2f} per the {src_en}"
            + (f" — the value before change order(s) {nos}; the amended value {amended:,.2f} is checked on the COC's final-value field." if ok else "")
            + (f" — the value as amended by change order(s) {nos} ({am.total_with_vat:+,.2f} incl. VAT)." if matches_amended and not ok else "")
            + (f"; neither the original nor the amended value ({amended:,.2f} after change order(s) {nos})." if not (ok or matches_amended) else "")
        ),
        detail_ar=(
            f"قيمة العقد في المحضر {coc.contract_value_with_vat:,.2f} مقابل {expected:,.2f} وفق {src_ar}"
            + (f" — القيمة قبل أمر/أوامر التغيير {nos_ar}؛ وتُفحص القيمة المعدّلة {amended:,.2f} في حقل القيمة النهائية بالمحضر." if ok else "")
            + (f" — القيمة المعدّلة بأمر/أوامر التغيير {nos_ar} ({am.total_with_vat:+,.2f} شامل الضريبة)." if matches_amended and not ok else "")
            + (f"؛ لا تطابق القيمة الأصلية ولا المعدّلة ({amended:,.2f} بعد أمر/أوامر التغيير {nos_ar})." if not (ok or matches_amended) else "")
        ),
        evidence=evidence,
    )


def _original_with_vat(claim: Claim, am: AmendedContract) -> tuple[float, str, str]:
    """The ORIGINAL contract value incl. VAT: the contract document's printed
    figure, else the original base + statutory 15%. (value, source_en,
    source_ar); 0 when nothing is known."""
    contract = claim.documents.contract
    if contract is not None and contract.value_with_vat > 0:
        return contract.value_with_vat, "contract document", "مستند العقد"
    if am.original > 0:
        return round(am.original * _VAT, 2), "claim header (base + 15% VAT)", "بيانات المطالبة (الأساس + 15٪)"
    return 0.0, "", ""


@check("coc_change_order")
def coc_change_order(claim: Claim, params: dict) -> CheckOutcome:
    """The client's check: the COC's printed قيمة طلب التغيير must equal the
    change orders filed on the contract, and its قيمة العقد النهائية the
    original value plus those changes. The VAT basis of the printed change
    value is unknown (client question): the incl-VAT sum is accepted first,
    then the excl-VAT sum; `basis` in the evidence records which matched."""
    coc = claim.documents.coc
    if coc is None:
        return _NO_COC
    am = amended_contract(claim)
    orders = am.valued
    printed = coc.change_order_value
    if not orders:
        if printed > 0:
            return CheckOutcome(
                ok=False,
                severity_override=Severity.warn,
                detail_en=(
                    f"The COC prints a change order value of {printed:,.2f} but no change order with a value is filed with the claim — "
                    "upload the change order so it can be checked against the COC."
                ),
                detail_ar=(
                    f"يطبع محضر الإنجاز قيمة طلب تغيير {printed:,.2f} بينما لا يوجد أمر تغيير ذو قيمة مرفق بالمطالبة — "
                    "يُرفق أمر التغيير ليُطابَق مع المحضر."
                ),
                evidence={"coc_change_order_value": printed, "coc_final_contract_value": coc.final_contract_value_with_vat},
            )
        return CheckOutcome(ok=None, detail_en="No change order to check the COC against.", detail_ar="لا يوجد أمر تغيير لمطابقته مع المحضر.")
    if printed == 0 and coc.final_contract_value_with_vat <= 0:
        # The print carries neither field (an older report layout, or a
        # scan the reader could not fully read): nothing to compare.
        return CheckOutcome(ok=None, detail_en="The COC does not print the change order fields.", detail_ar="لا يطبع المحضر حقول طلب التغيير.")
    sum_with_vat, sum_base = am.total_with_vat, am.total_base
    original_with_vat, _, _ = _original_with_vat(claim, am)
    expected_final = round(original_with_vat + sum_with_vat, 2) if original_with_vat > 0 else 0.0
    nos, nos_ar = _co_numbers(orders), _co_numbers_ar(orders)
    evidence: dict = {
        "coc_change_order_value": printed,
        "coc_final_contract_value": coc.final_contract_value_with_vat,
        "change_orders_total_with_vat": sum_with_vat,
        "change_orders_total": sum_base,
        "expected_final_contract_value_with_vat": expected_final,
        "basis": None,
        "change_orders": [_co_entry(co, True) for co in orders],
    }
    listing_en = "; ".join(f"{_co_describe(co)[0]}, {co.signed_with_vat():+,.2f} incl. VAT" for co in orders)
    listing_ar = "؛ ".join(f"{_co_describe(co)[1]}، {co.signed_with_vat():+,.2f} شامل الضريبة" for co in orders)

    if printed == 0:
        # The client's case: the change order is signed, the COC was created
        # without it — change value 0.00, final value stale.
        return CheckOutcome(
            ok=False,
            detail_en=(
                f"The COC prints change order value 0.00"
                + (f" and final contract value {coc.final_contract_value_with_vat:,.2f}" if coc.final_contract_value_with_vat > 0 else "")
                + f", but change order(s) {nos} are approved on this contract ({listing_en}) — the COC was issued without the change order. "
                + f"Expected change value {sum_with_vat:,.2f} incl. VAT ({sum_base:,.2f} excl. VAT)"
                + (f" and final contract value {expected_final:,.2f}." if expected_final else ".")
            ),
            detail_ar=(
                f"يطبع محضر الإنجاز قيمة طلب التغيير 0.00"
                + (f" وقيمة العقد النهائية {coc.final_contract_value_with_vat:,.2f}" if coc.final_contract_value_with_vat > 0 else "")
                + f" بينما يوجد أمر/أوامر تغيير معتمدة على هذا العقد ({listing_ar}) — صدر المحضر دون إدراج أمر التغيير. "
                + f"القيمة المتوقعة لطلب التغيير {sum_with_vat:,.2f} شامل الضريبة ({sum_base:,.2f} بدون الضريبة)"
                + (f" وقيمة العقد النهائية {expected_final:,.2f}." if expected_final else ".")
            ),
            evidence=evidence,
        )

    def _eq(printed_value: float, target: float) -> bool:
        # The print may carry a decrease as an absolute figure; a printed
        # MINUS is a fact, never matched against a positive sum.
        return abs(printed_value - target) <= _CO_TOL or (printed_value > 0 and target < 0 and abs(printed_value + target) <= _CO_TOL)

    basis = "with_vat" if _eq(printed, sum_with_vat) else "base" if _eq(printed, sum_base) else None
    evidence["basis"] = basis
    if basis is None:
        # Equal to ONE of the orders but not their sum: the log stopped at one
        # change order — name the missing ones.
        present = [co for co in orders if _eq(printed, co.signed_with_vat()) or _eq(printed, co.signed_base())]
        if present and len(orders) > 1:
            missing = [co for co in orders if co not in present]
            return CheckOutcome(
                ok=False,
                severity_override=Severity.warn,
                detail_en=(
                    f"The COC's change order value {printed:,.2f} equals change order {_co_numbers(present)} alone; "
                    f"change order(s) {_co_numbers(missing)} ({'; '.join(_co_describe(co)[0] for co in missing)}) are not included — "
                    f"expected {sum_with_vat:,.2f} incl. VAT ({sum_base:,.2f} excl. VAT)"
                    + (f" and final contract value {expected_final:,.2f}." if expected_final else ".")
                ),
                detail_ar=(
                    f"قيمة طلب التغيير في المحضر {printed:,.2f} تساوي أمر التغيير {_co_numbers_ar(present)} وحده؛ "
                    f"أمر/أوامر التغيير {_co_numbers_ar(missing)} ({'؛ '.join(_co_describe(co)[1] for co in missing)}) غير مدرجة — "
                    f"المتوقع {sum_with_vat:,.2f} شامل الضريبة ({sum_base:,.2f} بدون الضريبة)"
                    + (f" وقيمة العقد النهائية {expected_final:,.2f}." if expected_final else ".")
                ),
                evidence=evidence,
            )
        return CheckOutcome(
            ok=False,
            detail_en=(
                f"The COC's change order value {printed:,.2f} does not match the filed change order(s) {nos}: "
                f"{sum_with_vat:,.2f} incl. VAT / {sum_base:,.2f} excl. VAT ({listing_en})."
            ),
            detail_ar=(
                f"قيمة طلب التغيير في المحضر {printed:,.2f} لا تطابق أمر/أوامر التغيير المرفقة {nos_ar}: "
                f"{sum_with_vat:,.2f} شامل الضريبة / {sum_base:,.2f} بدون الضريبة ({listing_ar})."
            ),
            evidence=evidence,
        )
    basis_en = "incl. VAT" if basis == "with_vat" else "excl. VAT"
    basis_ar = "شامل الضريبة" if basis == "with_vat" else "بدون الضريبة"
    final = coc.final_contract_value_with_vat
    if final > 0 and expected_final > 0 and abs(final - expected_final) > _CO_TOL:
        return CheckOutcome(
            ok=False,
            detail_en=(
                f"The COC's change order value {printed:,.2f} ({basis_en}) matches change order(s) {nos}, but its final contract value "
                f"{final:,.2f} should be {expected_final:,.2f} (original {original_with_vat:,.2f} incl. VAT {sum_with_vat:+,.2f}) — "
                f"difference {final - expected_final:+,.2f}."
            ),
            detail_ar=(
                f"قيمة طلب التغيير في المحضر {printed:,.2f} ({basis_ar}) تطابق أمر/أوامر التغيير {nos_ar}، لكن قيمة العقد النهائية فيه "
                f"{final:,.2f} والمفترض {expected_final:,.2f} (الأصلية {original_with_vat:,.2f} شامل الضريبة {sum_with_vat:+,.2f}) — "
                f"الفارق {final - expected_final:+,.2f}."
            ),
            evidence=evidence,
        )
    return CheckOutcome(
        ok=True,
        detail_en=(
            f"The COC includes the change order(s) {nos}: change value {printed:,.2f} ({basis_en}) matches ({listing_en})"
            + (f"; final contract value {final:,.2f} = original {original_with_vat:,.2f} {sum_with_vat:+,.2f}." if final > 0 and expected_final > 0 else ".")
        ),
        detail_ar=(
            f"يتضمن محضر الإنجاز أمر/أوامر التغيير {nos_ar}: قيمة طلب التغيير {printed:,.2f} ({basis_ar}) مطابقة ({listing_ar})"
            + (f"؛ قيمة العقد النهائية {final:,.2f} = الأصلية {original_with_vat:,.2f} {sum_with_vat:+,.2f}." if final > 0 and expected_final > 0 else ".")
        ),
        evidence=evidence,
    )


@check("coc_contract_end_matches")
def coc_contract_end_matches(claim: Claim, params: dict) -> CheckOutcome:
    """تاريخ نهاية التعميد / العقد on the COC vs the contract end date the
    claim runs its delay inference on — the ERP's own view of the deadline
    must not differ from the contract's."""
    coc = claim.documents.coc
    if coc is None:
        return _NO_COC
    coc_end = _parse_date(coc.contract_end_date)
    original = _original_end(claim)
    am = amended_contract(claim)
    amended = _parse_date(am.end_date)
    end = original or amended
    if coc_end is None or end is None:
        return CheckOutcome(ok=None, detail_en="Contract end date missing on the COC or on the contract.", detail_ar="تاريخ نهاية العقد غير متوفر في المحضر أو في العقد.")
    extension = amended if amended is not None and original is not None and amended != original else None
    ext_nos = _co_numbers([co for co in am.applied if _parse_date(co.new_end_date) == amended]) if extension else ""
    ext_nos_ar = _co_numbers_ar([co for co in am.applied if _parse_date(co.new_end_date) == amended]) if extension else ""
    evidence: dict = {"coc_end_date": coc_end.isoformat(), "contract_end": end.isoformat()}
    if extension:
        evidence["amended_end_date"] = extension.isoformat()
    evidence.update(_end_basis(claim)[0])
    # A contract that states a DURATION has its end date derived (anchor +
    # months); a day or two of slack there is not the COC citing another
    # deadline. The rulepack sets the allowance.
    if _coc_prints_month_first(claim):
        return CheckOutcome(
            ok=True,
            detail_en=(
                f"COC prints its dates in month/day order (D365 US locale): its contract end reads "
                f"{_swap_day_month(coc_end).isoformat()} — the contract's own deadline. (Day-first reading {coc_end.isoformat()} was a format artifact, not another date.)"
            ),
            detail_ar=(
                f"يطبع المحضر تواريخه بترتيب الشهر/اليوم (تنسيق D365 الأمريكي): نهاية العقد فيه "
                f"{_swap_day_month(coc_end).isoformat()} — وهي موعد العقد نفسه. (القراءة يوم/شهر {coc_end.isoformat()} أثر تنسيق لا تاريخاً آخر.)"
            ),
            evidence={**evidence, "coc_end_date": _swap_day_month(coc_end).isoformat(), "date_order": "month-first"},
        )
    tolerance = int(params.get("tolerance_days", 0))
    # With an extension the D365 print may carry the new deadline or the
    # original one (its change-order fields are checked separately): either
    # is the contract's deadline; a third date is not.
    apart_original = abs((coc_end - end).days)
    apart_amended = abs((coc_end - extension).days) if extension else apart_original
    apart = min(apart_original, apart_amended)
    ok = apart <= tolerance
    ext_en = f" Change order(s) {ext_nos} extend it to {extension.isoformat()}." if extension else ""
    ext_ar = f" أمر/أوامر التغيير {ext_nos_ar} تمدّده حتى {extension.isoformat()}." if extension else ""
    return CheckOutcome(
        ok=ok,
        detail_en=f"COC says the contract ends {coc_end.isoformat()}; the contract says {end.isoformat()}.{ext_en}" + ("" if ok else f" {apart} day(s) apart — the COC's deadline is not the contract's."),
        detail_ar=f"نهاية العقد في المحضر {coc_end.isoformat()}؛ في العقد {end.isoformat()}.{ext_ar}" + ("" if ok else f" فارق {_days_ar(apart)} — موعد المحضر ليس موعد العقد."),
        evidence=evidence,
    )


def _original_end(claim: Claim) -> date | None:
    """The contract's own end date: the claim header, else the contract
    document — before any change-order extension."""
    contract = claim.documents.contract
    return _parse_date(claim.contract_end_date) or (_parse_date(contract.end_date) if contract else None)


_ANCHOR_EN = {"commencement_date": "commencement date", "site_handover_date": "site handover date", "signing_date": "signing date"}
_ANCHOR_AR = {"commencement_date": "تاريخ بدء الأعمال", "site_handover_date": "تاريخ تسليم الموقع", "signing_date": "تاريخ توقيع العقد"}


def _end_basis(claim: Claim) -> tuple[dict, str, str]:
    """When the contract end date in use was COMPUTED (no document prints
    it: the term clause added to a dated event), the evidence rows and the
    sentence that let the reviewer trace it — the clause on its page of the
    contract, the event on its page of the minutes / COC. Empty when the
    end date was printed, or when the reviewer typed a different one."""
    c = claim.documents.contract
    if c is None or c.end_date_derived is None:
        return {}, "", ""
    typed = _parse_date(claim.contract_end_date)
    if typed is not None and typed != _parse_date(c.end_date):
        return {}, "", ""
    d, t = c.end_date_derived, c.term
    period_en = " + ".join(s for s in (f"{d.months} month(s)" if d.months else "", f"{d.days} day(s)" if d.days else "") if s)
    period_ar = " و".join(s for s in (f"{d.months} شهراً" if d.months else "", f"{d.days} يوماً" if d.days else "") if s)
    rows: list[dict] = []
    if t is not None:
        # Only what the clause states — an empty field is not a row.
        clause = {
            "term_months": d.months,
            "term_days": d.days,
            "runs_from": t.runs_from,
            "clause_ref": t.ref,
            "clause_text": t.text_ar,
        }
        rows.append({"document": "contract", "file": t.source_file or c.source_file, "page": t.page, **{k: v for k, v in clause.items() if v}})
    rows.append({
        "document": d.anchor_document or "other",
        "file": d.anchor_file,
        "page": d.anchor_page,
        "anchor_event": d.anchor,
        "anchor_date": d.anchor_date,
    })
    ref_en = f" (clause {t.ref})" if t is not None and t.ref else ""
    ref_ar = f" (البند {t.ref})" if t is not None and t.ref else ""
    en = f" Contract end {c.end_date} is computed: {_ANCHOR_EN.get(d.anchor, d.anchor)} {d.anchor_date} + {period_en} per the term clause{ref_en}; no document prints it."
    ar = f" نهاية العقد {c.end_date} محسوبة: {_ANCHOR_AR.get(d.anchor, d.anchor)} {d.anchor_date} + {period_ar} وفق بند مدة العقد{ref_ar}؛ لا يطبعها أي مستند."
    return {"contract_end_basis": rows}, en, ar


@check("coc_award_letter_matches")
def coc_award_letter_matches(claim: Claim, params: dict) -> CheckOutcome:
    """رقم خطاب الترسية on the COC vs the award letter filed with the claim."""
    coc = claim.documents.coc
    if coc is None:
        return _NO_COC
    letter = next((a for a in claim.documents.detected_attachments if a.doc_key == "award letter"), None)
    ref = (letter.fields.get("reference_no") if letter else "") or ""
    if not coc.award_letter_no or not ref:
        return CheckOutcome(ok=None, detail_en="No award letter number to compare (COC or filed letter).", detail_ar="لا يوجد رقم خطاب ترسية للمقارنة (في المحضر أو في الخطاب المرفق).")
    tier = _ident_tier(coc.award_letter_no, ref)
    evidence = {"coc_award_letter": coc.award_letter_no, "vendor_file": [_doc_entry(letter, reference_no=ref)]}
    if tier == "exact":
        return CheckOutcome(
            ok=True,
            detail_en=f"COC cites award letter {coc.award_letter_no}, the letter on file.",
            detail_ar=f"يشير المحضر إلى خطاب الترسية {coc.award_letter_no}، وهو الخطاب المرفق.",
            evidence=evidence,
        )
    # The COC is a born-digital D365 print, witnessed by its text layer; the
    # letter is usually a scan — its OCR witness decides how this is worded.
    soft = _soft(tier, _unconfirmed(letter, "reference_no"))
    return CheckOutcome(
        ok=False,
        detail_en=f"COC cites award letter {coc.award_letter_no}; the filed award letter reads {ref}" + (f" — {_SOFT_EN}." if soft else "."),
        detail_ar=f"يشير المحضر إلى خطاب الترسية {coc.award_letter_no}؛ الخطاب المرفق يُقرأ {ref}" + (f" — {_SOFT_AR}." if soft else "."),
        evidence=evidence,
    )


def _filed(claim: Claim, doc_key: str) -> DetectedAttachment | None:
    """The first vendor-file document of a kind filed with the claim."""
    return next((a for a in claim.documents.detected_attachments if a.doc_key == doc_key), None)


def _contract_ref_match(a: str, b: str) -> bool:
    """Contract / tender numbers as printed on different documents: "RFQ24/117"
    on the letter, "P RFQ24/117" on the minutes, "RFQ24-117" in the header."""
    ka, kb = _ident_key(a), _ident_key(b)
    return bool(ka and kb) and (ka == kb or ka.endswith(kb) or kb.endswith(ka))


def _money(value: str) -> float:
    try:
        return float((value or "").translate(_AR_DIGITS_RULES).replace(",", "").replace(" ", "") or 0)
    except ValueError:
        return 0.0


# ── graded disagreement ──────────────────────────────────────────────────────
# Two documents printing the same fact are compared in code, always: the
# comparison is free. What a DISAGREEMENT means is graded: values one vision
# slip apart (a transposition, one digit substituted / dropped / added) look
# exactly like a misread — and exactly like a typo on the vendor's letter.
# Only the page's own witness (DetectedAttachment.witness: the text layer of
# a born-digital file, a deterministic OCR of a scan) tells those apart. A
# slip on a value the page could NOT confirm is a reading for the reviewer to
# check, worded so and downgraded to warn; a slip both pages confirm, or a
# far disagreement, is the rule's finding at its own severity. Nothing here
# corrects a value toward the other document — the witness only ever settles
# a value against its own page, at read time.


def _ident_tier(a: str, b: str) -> str:
    """"exact" / "slip" / "far" for two identifiers in comparison form."""
    from app.services.extraction.text_layer import near

    ka, kb = _ident_key(a), _ident_key(b)
    return "exact" if ka == kb else "slip" if near(ka, kb) else "far"


def _ref_tier(printed: str, expected: str) -> str:
    """Contract / tender numbers, suffix-tolerant like _contract_ref_match:
    "P RFQ24/117" is exact for "RFQ24/117"; a slip is judged on the aligned tails."""
    from app.services.extraction.text_layer import near

    if _contract_ref_match(printed, expected):
        return "exact"
    ka, kb = _ident_key(printed), _ident_key(expected)
    if not ka or not kb:
        return "far"
    n = min(len(ka), len(kb))
    return "slip" if near(ka, kb) or near(ka[-n:], kb[-n:]) else "far"


def _amount_tier(a: float, b: float, tol: float = 1.0) -> str:
    from app.services.extraction.text_layer import near

    if abs(a - b) <= tol:
        return "exact"
    return "slip" if near(f"{a:.2f}", f"{b:.2f}") else "far"


def _unconfirmed(a: DetectedAttachment | None, field: str) -> bool:
    """Whether a value read from a vendor-file document was NOT found on its
    own page — no text layer or OCR, or nothing printed near it. No status at
    all counts as unconfirmed: the safe direction."""
    return a is not None and a.witness.get(field) not in ("printed", "corrected")


def _soft(tier: str, *unconfirmed: bool) -> bool:
    """A one-slip disagreement involving a value no page confirmed."""
    return tier == "slip" and any(unconfirmed)


_SOFT_EN = "one digit apart, and the page could not confirm the reading — check the number on the page"
_SOFT_AR = "الفرق رقم واحد ولم تتأكد القراءة من الصفحة — راجع الرقم على الصفحة"


@check("contract_package_consistent")
def contract_package_consistent(claim: Claim, params: dict) -> CheckOutcome:
    """The award letter and the commencement minutes filed with the contract
    (step 2) describe THIS contract: the same tender / contract number, the
    same awarded amount, the same term — and the minutes cite the award
    letter on file. A mismatch means the wrong document was filed, or the
    right one for another contract; either way the deadline and the ceiling
    the later gates run on would be someone else's."""
    contract = claim.documents.contract
    letter, minutes = _filed(claim, "award letter"), _filed(claim, "work commencement")
    if letter is None and minutes is None:
        return CheckOutcome(
            ok=None,
            detail_en="No award letter or commencement minutes filed with the contract.",
            detail_ar="لم يُرفق خطاب ترسية أو محضر بدء أعمال مع العقد.",
        )
    contract_no = (contract.contract_no if contract else "") or claim.po_no or ""
    value_with_vat = (
        contract.value_with_vat if contract and contract.value_with_vat
        else round(claim.contract_value * 1.15, 2) if claim.contract_value else 0.0
    )
    term_months = contract.term.months if contract and contract.term else 0
    own: dict = {k: v for k, v in (("contract_no", contract_no), ("contract_value_with_vat", value_with_vat or None), ("term_months", term_months or None)) if v}
    evidence: dict = {"contract": own, "vendor_file": []}
    problems_en: list[str] = []
    problems_ar: list[str] = []
    soft: list[bool] = []  # per problem: a one-slip disagreement on a value its page could not confirm
    compared = 0
    keys = ("contract_no", "award_letter_no", "commencement_date", "contract_value_with_vat", "term_months", "reference_no", "issue_date")
    for a in (letter, minutes):
        if a is not None:
            evidence["vendor_file"].append(_doc_entry(a, **{k: a.fields[k] for k in keys if a.fields.get(k)}))

    # The contract side is taken as confirmed: its header has the focused
    # verify read and the text-layer / page-OCR witness of the main reader.
    def compare_ref(a: DetectedAttachment | None, field: str, expected: str, what_en: str, what_ar: str) -> None:
        nonlocal compared
        printed = a.fields.get(field) if a else ""
        if not a or not printed or not expected:
            return
        compared += 1
        tier = _ref_tier(printed, expected)
        if tier != "exact":
            soft.append(_soft(tier, _unconfirmed(a, field)))
            problems_en.append(f"{_att_label(a)[0]} {what_en} {printed}, not {expected}" + (f" ({_SOFT_EN})" if soft[-1] else ""))
            problems_ar.append(f"{_att_label(a)[1]} {what_ar} {printed} لا {expected}" + (f" ({_SOFT_AR})" if soft[-1] else ""))

    def compare_amount(a: DetectedAttachment | None) -> None:
        nonlocal compared
        printed = _money(a.fields.get("contract_value_with_vat", "")) if a else 0.0
        if not a or not printed or not value_with_vat:
            return
        compared += 1
        tier = _amount_tier(printed, value_with_vat)
        if tier != "exact":
            soft.append(_soft(tier, _unconfirmed(a, "contract_value_with_vat")))
            problems_en.append(f"{_att_label(a)[0]} states {printed:,.2f} incl. VAT; the contract's value is {value_with_vat:,.2f}" + (f" ({_SOFT_EN})" if soft[-1] else ""))
            problems_ar.append(f"{_att_label(a)[1]} يذكر {printed:,.2f} شامل الضريبة؛ قيمة العقد {value_with_vat:,.2f}" + (f" ({_SOFT_AR})" if soft[-1] else ""))

    compare_ref(letter, "contract_no", contract_no, "awards tender", "يرسي المنافسة")
    compare_ref(minutes, "contract_no", contract_no, "is for project", "يخص المشروع")
    compare_amount(letter)
    compare_amount(minutes)
    if letter is not None and letter.fields.get("term_months") and term_months:
        compared += 1
        if _money(letter.fields["term_months"]) != term_months:
            soft.append(False)  # a term is two digits, often also spelt out — no slip tier
            problems_en.append(f"{_att_label(letter)[0]} sets a term of {letter.fields['term_months']} months; the contract's clause says {term_months}")
            problems_ar.append(f"{_att_label(letter)[1]} يحدد المدة بـ {letter.fields['term_months']} شهراً؛ بند العقد يقول {term_months}")
    # The award letter NUMBER cited by the minutes is its own warn rule
    # (minutes_cite_filed_letter): it drives no downstream figure.
    if not compared:
        return CheckOutcome(
            ok=None,
            detail_en="The filed documents print nothing that can be matched against the contract (number, value, term).",
            detail_ar="لا تطبع المستندات المرفقة ما يمكن مطابقته مع العقد (الرقم، القيمة، المدة).",
            evidence=evidence,
        )
    filed = [a for a in (letter, minutes) if a is not None]
    filed_en = " and ".join(_att_label(a)[0].split(" — ")[0] for a in filed)
    filed_ar = " و".join(_att_label(a)[1].split(" — ")[0] for a in filed)
    agree_en = "match the contract on every value they print" if len(filed) > 1 else "matches the contract on every value it prints"
    agree_ar = "يطابقان العقد في كل ما يطبعانه" if len(filed) > 1 else "يطابق العقد في كل ما يطبعه"
    return CheckOutcome(
        ok=not problems_en,
        detail_en=("; ".join(problems_en) + ".") if problems_en else f"The {filed_en} {agree_en} (number, value, term).",
        detail_ar=("؛ ".join(problems_ar) + ".") if problems_ar else f"{filed_ar} {agree_ar} (الرقم، القيمة، المدة).",
        evidence=evidence,
        # Every problem a one-slip reading no page confirmed: the reviewer
        # reads the page, the claim is not rejected on it.
        severity_override=Severity.warn if problems_en and all(soft) else None,
    )


@check("minutes_cite_filed_letter")
def minutes_cite_filed_letter(claim: Claim, params: dict) -> CheckOutcome:
    """The commencement minutes name the award letter they follow; the filed
    letter carries that number. The number changes nothing downstream — it
    corroborates the package — so this is a warn rule; and because the
    letter is usually a scan, a one-digit disagreement its OCR could not
    confirm is worded as a reading to check, not as the wrong document.
    (2026-09-08: the reader transposed a scanned letter's number and, with
    this comparison inside the fail-severity package rule, a genuine claim
    was rejected.)"""
    letter, minutes = _filed(claim, "award letter"), _filed(claim, "work commencement")
    cited = (minutes.fields.get("award_letter_no") if minutes else "") or ""
    ref = (letter.fields.get("reference_no") if letter else "") or ""
    if not cited or not ref:
        return CheckOutcome(
            ok=None,
            detail_en="No award letter number to compare (minutes and letter both filed, both printing the number).",
            detail_ar="لا يوجد رقم خطاب ترسية للمقارنة (يلزم المحضر والخطاب معاً وأن يطبع كلاهما الرقم).",
        )
    evidence = {"vendor_file": [_doc_entry(letter, reference_no=ref), _doc_entry(minutes, award_letter_no=cited)]}
    tier = _ident_tier(cited, ref)
    if tier == "exact":
        return CheckOutcome(
            ok=True,
            detail_en=f"The commencement minutes cite award letter {cited}, the letter on file.",
            detail_ar=f"يشير محضر بدء الأعمال إلى خطاب الترسية {cited}، وهو الخطاب المرفق.",
            evidence=evidence,
        )
    soft = _soft(tier, _unconfirmed(minutes, "award_letter_no"), _unconfirmed(letter, "reference_no"))
    return CheckOutcome(
        ok=False,
        detail_en=f"The commencement minutes cite award letter {cited}; the filed letter reads {ref}" + (f" — {_SOFT_EN}." if soft else "."),
        detail_ar=f"يشير محضر بدء الأعمال إلى خطاب الترسية {cited}؛ الخطاب المرفق يُقرأ {ref}" + (f" — {_SOFT_AR}." if soft else "."),
        evidence=evidence,
    )


@check("coc_site_handover_matches_minutes")
def coc_site_handover_matches_minutes(claim: Claim, params: dict) -> CheckOutcome:
    """The COC's تاريخ محضر تسليم الموقع / بداية الخدمة is D365's restatement
    of when the works started; the commencement minutes are the record. The
    contract's term runs from the minutes — a COC that says otherwise moves
    the deadline every delay check runs on."""
    coc = claim.documents.coc
    if coc is None:
        return _NO_COC
    minutes = _filed(claim, "work commencement")
    if minutes is None:
        return CheckOutcome(
            ok=None,
            detail_en="No commencement minutes filed with the contract (step 2) to compare the COC's start date against.",
            detail_ar="لم يُرفق محضر بدء الأعمال مع العقد (الخطوة ٢) لمقارنة تاريخ البدء في محضر الإنجاز به.",
        )
    start = _parse_date(minutes.fields.get("commencement_date") or minutes.fields.get("issue_date") or "")
    handover = _parse_date(coc.site_handover_date)
    if start is None or handover is None:
        return CheckOutcome(
            ok=None,
            detail_en="The COC's site handover date or the minutes' commencement date is not printed — nothing to compare.",
            detail_ar="تاريخ تسليم الموقع في المحضر أو تاريخ البدء في محضر بدء الأعمال غير مطبوع — لا يوجد ما يُقارن.",
        )
    if handover != start and _coc_prints_month_first(claim) and _swap_day_month(handover) == start:
        handover = _swap_day_month(handover) or handover  # same report, same date order
    evidence = {
        "coc_site_handover_date": handover.isoformat(),
        "vendor_file": [_doc_entry(minutes, commencement_date=start.isoformat())],
    }
    if handover == start:
        return CheckOutcome(
            ok=True,
            detail_en=f"The COC's site handover / start date {handover.isoformat()} is the commencement minutes' date.",
            detail_ar=f"تاريخ تسليم الموقع / بداية الخدمة في محضر الإنجاز {handover.isoformat()} هو تاريخ محضر بدء الأعمال.",
            evidence=evidence,
        )
    apart = (handover - start).days
    return CheckOutcome(
        ok=False,
        detail_en=f"The COC says the works started {handover.isoformat()}; the commencement minutes say {start.isoformat()} ({abs(apart)} day(s) apart). The contract's term runs from the minutes.",
        detail_ar=f"يذكر محضر الإنجاز أن الأعمال بدأت في {handover.isoformat()} بينما محضر بدء الأعمال يقول {start.isoformat()} (فارق {_days_ar(apart)}). مدة العقد تُحتسب من محضر البدء.",
        evidence=evidence,
    )


@check("coc_delay_vs_penalties")
def coc_delay_vs_penalties(claim: Claim, params: dict) -> CheckOutcome:
    coc = claim.documents.coc
    penalties = claim.documents.penalties
    if coc is None:
        return CheckOutcome(ok=None, detail_en="No COC generated yet.", detail_ar="لم يصدر محضر الإنجاز بعد.")
    total_penalties = sum(p.amount for p in penalties)
    contradiction = total_penalties > 0 and coc.has_delay is False and coc.has_stoppage is False and coc.has_observations is False
    return CheckOutcome(
        ok=not contradiction,
        detail_en=(
            f"Vendor has {len(penalties)} penalty(ies) totalling {total_penalties:,.2f}, but the COC states no delay, no stoppage and no observations."
            if contradiction
            else "COC delay/stoppage/observation answers are consistent with the penalty record."
        ),
        detail_ar=(
            f"على المورد غرامات بمجموع {total_penalties:,.2f} بينما يذكر محضر الإنجاز عدم وجود تأخير أو إيقاف أو ملاحظات."
            if contradiction
            else "إجابات المحضر متسقة مع سجل الغرامات."
        ),
        evidence={"penalties_total": total_penalties, "coc_has_delay": coc.has_delay, "coc_has_stoppage": coc.has_stoppage, "coc_has_observations": coc.has_observations},
    )


_DATE_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
_DMY_RE = re.compile(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?!\d)")


def _days_ar(n: int) -> str:
    """Arabic count form for days: يوم واحد / يومان / 3-10 أيام / 11+ يوماً."""
    n = abs(n)
    if n == 1:
        return "يوم واحد"
    if n == 2:
        return "يومين"
    if 3 <= n <= 10:
        return f"{n} أيام"
    return f"{n} يوماً"


def _parse_date(value: str) -> date | None:
    """ISO first; else the printed Saudi day-month-year ("12-07-2026") — the
    extractor normalises to ISO, this is the belt to its braces: a date the
    rules cannot parse silently disables every delay check."""
    m = _DATE_RE.search(value or "")
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _DMY_RE.search(value or "")
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    return None


def _swap_day_month(d: date | None) -> date | None:
    """The same print read in the other day/month order; None when the swap
    is not a real date (day > 12 pins the convention)."""
    if d is None:
        return None
    try:
        return date(d.year, d.day, d.month)
    except ValueError:
        return None


def _coc_prints_month_first(claim: Claim) -> bool:
    """Detect a COC printed in US month/day order — the client's D365 report
    locale — while the contract (and this system) read day-first. Anchor: the
    COC's contract-end equals the contract's deadline ONLY once day and month
    are swapped. Fielded 2026-09-02 (VRM-900005): COC "07/01/2026" meant
    1 July, was read as 7 January — 175 phantom days. One anchor decides for
    the whole document; a report never mixes conventions within itself."""
    coc = claim.documents.coc
    if coc is None:
        return False
    coc_end = _parse_date(coc.contract_end_date)
    if coc_end is None:
        return False
    # The COC may print the contract's own deadline or the one a change
    # order extended it to — the anchor holds against either.
    ends = [d for d in (_original_end(claim), _parse_date(amended_contract(claim).end_date)) if d is not None]
    return any(coc_end != end and _swap_day_month(coc_end) == end for end in ends)


def _completion_vs_end(claim: Claim) -> tuple[date | None, date | None, str]:
    """(contract end, acceptance date, acceptance label) — the date pair the
    delay inference runs on. Contract end comes from the claim header, else the
    contract document, else the deadline the COC itself prints (the ERP's
    view — coc_contract_end_matches flags it when it differs from the
    contract's); the acceptance date is the COC date for works and the
    receipt date for goods. Either side may be None (unknown)."""
    coc, rec = claim.documents.coc, claim.documents.receipt
    # A change order that extends the term moves the deadline every delay
    # inference runs on (amended_contract); the original stays in evidence.
    end = (
        _parse_date(amended_contract(claim).end_date)
        or _original_end(claim)
        or (_parse_date(coc.contract_end_date) if coc else None)
    )
    if claim.contract_kind is ContractKind.goods:
        return end, (_parse_date(rec.receipt_date) if rec else None), "delivery date"
    done = _parse_date(coc.coc_date) if coc else None
    if done and _coc_prints_month_first(claim):
        done = _swap_day_month(done) or done  # same report, same date order
    return end, done, "COC date"


@check("delay_from_dates")
def delay_from_dates(claim: Claim, params: dict) -> CheckOutcome:
    """Infer delay from dates alone — independent of what the COC declares and
    of whether anyone logged a penalty. Contractual end date (claim header,
    else the contract document) vs the acceptance date (COC date for works,
    receipt date for goods)."""
    coc = claim.documents.coc
    end, done, done_label = _completion_vs_end(claim)
    if end is None or done is None:
        return CheckOutcome(
            ok=None,
            detail_en="Contract end date or acceptance date not available — delay cannot be inferred.",
            detail_ar="تاريخ نهاية العقد أو تاريخ الاستلام غير متوفر — يتعذر استنتاج التأخير.",
        )
    delay = (done - end).days
    penalties_total = round(sum(p.amount for p in claim.documents.penalties), 2)
    original_end = _original_end(claim)
    extended = original_end is not None and original_end != end
    evidence = {
        "contract_end": (original_end or end).isoformat(),
        "completion_date": done.isoformat(),
        "delay_days": max(delay, 0),
        "penalties_total": penalties_total,
    }
    if extended:
        evidence["amended_end_date"] = end.isoformat()
    if coc is not None:
        evidence["coc_has_delay"] = coc.has_delay
        if coc.delay_days:
            evidence["coc_delay_days"] = coc.delay_days
    basis, basis_en, basis_ar = _end_basis(claim)
    evidence.update(basis)
    ext_en = (f" (contract end {original_end.isoformat()} extended to {end.isoformat()} by change order)" if extended else "") + basis_en
    ext_ar = (f" (نهاية العقد {original_end.isoformat()} مُدِّدت حتى {end.isoformat()} بأمر تغيير)" if extended else "") + basis_ar
    if delay <= 0:
        return CheckOutcome(
            ok=True,
            detail_en=f"{done_label.capitalize()} {done.isoformat()} is within the contract period (ends {end.isoformat()}, {-delay} day(s) to spare).{ext_en}",
            detail_ar=f"تاريخ الاستلام {done.isoformat()} ضمن مدة العقد (تنتهي في {end.isoformat()}، قبل الموعد بـ {_days_ar(delay)}).{ext_ar}",
            evidence=evidence,
        )
    if claim.contract_kind is ContractKind.works and coc is not None and coc.has_delay is False:
        return CheckOutcome(
            ok=False,
            detail_en=f"The dates show {delay} day(s) of delay ({done_label} {done.isoformat()} vs contract end {end.isoformat()}) but the COC declares no delay — contradiction.{ext_en}",
            detail_ar=f"التواريخ تُظهر تأخيراً قدره {_days_ar(delay)} (تاريخ المحضر {done.isoformat()} مقابل نهاية العقد {end.isoformat()}) بينما يذكر محضر الإنجاز عدم وجود تأخير — تناقض.{ext_ar}",
            evidence=evidence,
        )
    if penalties_total <= 0:
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en=f"{delay} day(s) of delay per the dates ({done_label} {done.isoformat()} vs contract end {end.isoformat()}) with no penalty on record — assess the delay penalty under the contract / procurement law.{ext_en}",
            detail_ar=f"تأخير قدره {_days_ar(delay)} وفق التواريخ (الاستلام {done.isoformat()} مقابل نهاية العقد {end.isoformat()}) دون غرامة مسجلة — يلزم تقدير غرامة التأخير وفق العقد / نظام المنافسات.{ext_ar}",
            evidence=evidence,
        )
    return CheckOutcome(
        ok=True,
        detail_en=f"{delay} day(s) of delay per the dates; penalties totalling {penalties_total:,.2f} are on record.{ext_en}",
        detail_ar=f"تأخير قدره {_days_ar(delay)} وفق التواريخ؛ غرامات بمجموع {penalties_total:,.2f} مسجلة.{ext_ar}",
        evidence=evidence,
    )


@check("penalties_vs_contract_terms")
def penalties_vs_contract_terms(claim: Claim, params: dict) -> CheckOutcome:
    """Measure the penalty RECORD against the contract's own penalty CLAUSES,
    as read from the contract document (extraction/structuring.py).

    Deterministic on what the clauses allow computing:
    - a per-day / per-week delay rate -> the expected penalty for the inferred
      delay (capped by the printed ceiling), compared to the recorded total;
    - a flat/max rate (e.g. "لا تتجاوز ١٠٪ من قيمة البند") -> presence when
      delay exists, and the ceiling as an upper bound;
    - a cap (٢٠٪ من قيمة العقد) -> the recorded total must not exceed it.
    """
    contract = claim.documents.contract
    terms = [t for t in (contract.penalty_terms if contract else []) if t.kind == "delay" and (t.rate_percent or t.cap_percent)]
    if not terms:
        return CheckOutcome(
            ok=None,
            detail_en="No penalty clause read from the contract — nothing to measure the penalty record against.",
            detail_ar="لم تُقرأ بنود غرامات من العقد — لا يوجد مرجع تعاقدي لمطابقة سجل الغرامات.",
        )
    cap_percent = max((t.cap_percent for t in terms), default=0.0)
    # The cap / rate basis is the contract value — as amended by the change
    # orders filed with the claim.
    ceiling, am = _ceiling(claim)
    basis_amount = ceiling or (contract.value_base if contract else 0.0)

    def _contract_basis(t: PenaltyTerm) -> bool:
        return not t.basis or "عقد" in t.basis or "contract" in t.basis.lower()

    # The clause to cite: a rate the check can actually COMPUTE with (per
    # day/week of the contract value) beats everything; otherwise the
    # headline clause — the highest rate, its own cap first. A line-scoped
    # "2.5% per week of the delayed works" must not displace "up to 10% of
    # the line value, total capped at 20%" just because it names a period.
    term = max(terms, key=lambda t: (bool(t.per) and _contract_basis(t), bool(t.cap_percent), t.rate_percent))
    penalties_total = round(sum(p.amount for p in claim.documents.penalties), 2)
    end, done, done_label = _completion_vs_end(claim)

    # A clause that names no rate (the SDB template defers it to the tender
    # conditions) is described as such — never as "0%", which reads as a
    # real rate the reviewer would then look for on the page.
    if term.rate_percent:
        term_ar = f"غرامة تأخير {term.rate_percent:g}٪" + {"day": " عن كل يوم", "week": " عن كل أسبوع"}.get(term.per, "")
        term_en = f"delay penalty {term.rate_percent:g}%" + {"day": " per day", "week": " per week"}.get(term.per, "")
        if term.basis:
            term_ar += f" من {term.basis}"
            term_en += f" of {term.basis}"
    else:
        term_ar = "غرامة تأخير بنسبة غير محددة في البند (وفق كراسة الشروط)"
        term_en = "a delay penalty at a rate the clause does not state (per the tender conditions)"
    if cap_percent:
        term_ar += f" بحد أقصى {cap_percent:g}٪"
        term_en += f", capped at {cap_percent:g}%"
    # The expected amount is only computable when the rate applies to the
    # CONTRACT VALUE. A line-scoped basis (قيمة البند / الأعمال المتأخرة)
    # cannot be extrapolated to the whole contract — the clause is cited and
    # a penalty demanded, but no figure is invented.
    basis_is_contract = _contract_basis(term)
    # Only what the clause states is a row; a field it lacks is not "—".
    clause: dict = {"rate_percent": term.rate_percent} if term.rate_percent else {"rate": "not_stated"}
    clause.update({k: v for k, v in (("per", term.per), ("basis", term.basis), ("cap_percent", cap_percent), ("clause_ref", term.ref)) if v})
    evidence: dict = {"contract_penalty": clause}
    if end is not None:
        evidence["contract_end"] = end.isoformat()
    if done is not None:
        evidence["completion_date"] = done.isoformat()
    evidence["penalties_total"] = penalties_total
    evidence.update(_co_evidence(am))
    if am.end_date and _original_end(claim) is not None and _parse_date(am.end_date) != _original_end(claim):
        evidence["amended_end_date"] = am.end_date
    evidence.update(_end_basis(claim)[0])

    # The ceiling as an amount — shown whenever it can be valued, since it is
    # what the recorded total is measured against on every pass.
    cap_amount = round(cap_percent / 100.0 * basis_amount, 2) if cap_percent and basis_amount else 0.0
    if cap_amount:
        evidence["cap_basis_amount"] = round(basis_amount, 2)
        evidence["cap_amount"] = cap_amount
    cap_en = (
        f" within the ceiling of {cap_percent:g}% of the contract value ({cap_amount:,.2f})" if cap_amount
        else f"; the {cap_percent:g}% ceiling cannot be valued without a contract value on the claim" if cap_percent
        else ""
    )
    cap_ar = (
        f" ضمن الحد الأقصى {cap_percent:g}٪ من قيمة العقد ({cap_amount:,.2f})" if cap_amount
        else f"؛ ولا يمكن تقدير الحد الأقصى {cap_percent:g}٪ دون قيمة عقد في المطالبة" if cap_percent
        else ""
    )
    if cap_amount and penalties_total > cap_amount + 0.01:
        return CheckOutcome(
            ok=False,
            detail_en=(
                f"Recorded penalties {penalties_total:,.2f} exceed the contract's ceiling of {cap_percent:g}% "
                f"of the contract value ({cap_amount:,.2f})."
            ),
            detail_ar=(
                f"الغرامات المسجلة {penalties_total:,.2f} تتجاوز الحد الأقصى التعاقدي {cap_percent:g}٪ "
                f"من قيمة العقد ({cap_amount:,.2f})."
            ),
            evidence=evidence,
        )

    if end is None or done is None:
        return CheckOutcome(
            ok=None,
            detail_en=f"Contract sets {term_en}, but the delay cannot be inferred (missing contract end or acceptance date).",
            detail_ar=f"ينص العقد على {term_ar}، لكن يتعذر استنتاج التأخير (تاريخ نهاية العقد أو تاريخ الاستلام غير متوفر).",
            evidence=evidence,
        )
    delay = max((done - end).days, 0)
    evidence["delay_days"] = delay
    if delay == 0:
        return CheckOutcome(
            ok=True,
            detail_en=f"Contract sets {term_en}; {done_label} {done.isoformat()} is on time — no penalty due.",
            detail_ar=f"ينص العقد على {term_ar}؛ الاستلام في {done.isoformat()} ضمن المدة — لا غرامة مستحقة.",
            evidence=evidence,
        )

    # Delay exists. Compute the expected amount when the clause gives a time
    # rate over the contract value; otherwise the clause still demands an
    # assessment (bounded by cap).
    units = delay if term.per == "day" else (-(-delay // 7) if term.per == "week" else 0)
    expected = (
        round(min(term.rate_percent / 100.0 * units * basis_amount, cap_amount or float("inf")), 2)
        if units and basis_amount and basis_is_contract
        else 0.0
    )
    if expected:
        evidence["expected_penalty"] = expected
    if penalties_total <= 0:
        return CheckOutcome(
            ok=False,
            detail_en=(
                f"{delay} day(s) of delay and the contract sets {term_en}"
                + (f" — expected ≈ {expected:,.2f}" if expected else "")
                + ", but no penalty is on record."
            ),
            detail_ar=(
                f"تأخير قدره {_days_ar(delay)} وينص العقد على {term_ar}"
                + (f" — الغرامة المتوقعة ≈ {expected:,.2f}" if expected else "")
                + "، ولا توجد غرامة مسجلة."
            ),
            evidence=evidence,
        )
    if expected and penalties_total < expected - 0.01:
        return CheckOutcome(
            ok=False,
            severity_override=Severity.warn,
            detail_en=f"Recorded penalties {penalties_total:,.2f} are below the contract's expected {expected:,.2f} ({term_en} × {delay} day(s) of delay).",
            detail_ar=f"الغرامات المسجلة {penalties_total:,.2f} أقل من المتوقع تعاقدياً {expected:,.2f} ({term_ar} × {_days_ar(delay)}).",
            evidence=evidence,
        )
    if expected:
        return CheckOutcome(
            ok=True,
            detail_en=f"Recorded penalties {penalties_total:,.2f} meet the contract's expected {expected:,.2f} ({term_en} × {delay} day(s) of delay).",
            detail_ar=f"الغرامات المسجلة {penalties_total:,.2f} توافق المتوقع تعاقدياً {expected:,.2f} ({term_ar} × {_days_ar(delay)}).",
            evidence=evidence,
        )
    # No computable amount: the pass says exactly what was checked — a
    # penalty exists for the delay and sits under the ceiling — and what
    # was not: the figure itself.
    return CheckOutcome(
        ok=True,
        detail_en=(
            f"A penalty of {penalties_total:,.2f} is recorded for the {delay} day(s) of delay{cap_en}. "
            f"The contract sets {term_en}, so the amount itself cannot be verified against the contract."
        ),
        detail_ar=(
            f"غرامة مسجلة بمبلغ {penalties_total:,.2f} مقابل تأخير قدره {_days_ar(delay)}{cap_ar}. "
            f"ينص العقد على {term_ar}، فلا يمكن التحقق من المبلغ نفسه مقابل العقد."
        ),
        evidence=evidence,
    )


# --------------------------------------------------------------------------
# Pre-finance package checks
# --------------------------------------------------------------------------


@check("attachments_complete")
def attachments_complete(claim: Claim, params: dict) -> CheckOutcome:
    have = {a.strip().lower() for a in claim.documents.attachments}
    missing = [r for r in params.get("required", []) if r.strip().lower() not in have]
    return CheckOutcome(
        ok=not missing,
        detail_en=f"Missing attachments: {', '.join(missing)}" if missing else "All required attachments filed.",
        detail_ar=f"مرفقات ناقصة: {', '.join(missing)}" if missing else "جميع المرفقات المطلوبة موجودة.",
        evidence={"missing": missing},
    )


@check("vat_treatment_declared")
def vat_treatment_declared(claim: Claim, params: dict) -> CheckOutcome:
    inv = claim.documents.invoice
    if inv is None:
        return CheckOutcome(ok=None, detail_en="No invoice document.", detail_ar="لا توجد فاتورة.")
    ok = inv.vat_exempt or inv.vat_amount > 0
    return CheckOutcome(
        ok=ok,
        detail_en="Invoice neither charges VAT nor declares exemption." if not ok else ("VAT-exempt invoice." if inv.vat_exempt else "VAT charged."),
        detail_ar="الفاتورة لا تحتسب ضريبة ولا تصرح بالإعفاء." if not ok else ("فاتورة معفاة من الضريبة." if inv.vat_exempt else "الضريبة محتسبة."),
    )


# --------------------------------------------------------------------------
# Pre-finance identity / validity cross-checks
# --------------------------------------------------------------------------
# The prequalification agent's lesson (pre-qualification-agent, services/
# comparison.py + screening): an extracted value is a CLAIM TO CHECK, and a
# mismatch is an accusation — so every comparison here is deterministic,
# digit-script-normalised, and skips (ok=None) rather than guessing when a
# document does not print the value.


def _att_label(a: DetectedAttachment) -> tuple[str, str]:
    """(label_en, label_ar) naming a detected document the way the reviewer
    can find it: its type when identified, and always the uploaded file and
    the page the fields were read from — "other: 3000…" points nowhere."""
    from app.services.extraction.attachments import ATTACHMENT_TYPES

    en, ar, _ = ATTACHMENT_TYPES.get(a.doc_key, ("", "", []))
    where_en = f"{a.file_name} p. {a.page}" if a.page else a.file_name
    where_ar = f"{a.file_name} ص {a.page}" if a.page else a.file_name
    return (f"{en} — {where_en}" if en else where_en, f"{ar} — {where_ar}" if ar else where_ar)


def _doc_entry(a: DetectedAttachment, **values: str) -> dict:
    """One evidence row per vendor-file document: the values read, with the
    file and page they were read from — the UI turns those into a locate
    button, and two documents of the same kind never overwrite each other."""
    return {"document": a.doc_key, "file": a.file_name, "page": a.page, **values}


_AR_NAME_MARKS = re.compile(r"[ـً-ْٰ]")  # tatweel, harakat
_AR_NAME_FOLDS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه"})
_NAME_NON_WORD = re.compile(r"[^0-9a-zء-ي]+")


def _name_key(s: str) -> str:
    """A vendor name reduced to what survives any correct reading of the same
    printed words (hamza/ta-marbuta folds, harakat dropped) — mirrors the BoQ
    description normalisation in extraction/reconcile.py."""
    s = unicodedata.normalize("NFKC", (s or "")).translate(_AR_DIGITS_RULES).lower()
    s = _AR_NAME_MARKS.sub("", s).translate(_AR_NAME_FOLDS)
    return " ".join(t for t in _NAME_NON_WORD.split(s) if t)


def _digits(value: str) -> str:
    return re.sub(r"\D", "", (value or "").translate(_AR_DIGITS_RULES))


def _cr_ok(value: str) -> bool:
    """The legacy, region-coded registration number (1010…, 2050…, 4030…)."""
    d = _digits(value)
    return len(d) == 10 and not d.startswith("7")


def _unified_ok(value: str) -> bool:
    """The unified national number — 10 digits starting with 7, the
    registration number itself since the 2025 Commercial Register Law."""
    d = _digits(value)
    return len(d) == 10 and d.startswith("7")


def _vat_ok(value: str) -> bool:
    return zatca_qr.vat_number_ok(_digits(value))


# Only an identifier of the official shape enters a cross-document
# comparison: a "CR number" of five digits is a postal code the reader filed
# in the wrong slot — a reading problem for identifier_format to point at,
# never evidence of a second establishment. Each KIND is compared with its
# own kind: a 2025-format CR certificate prints only the unified number and
# the zakat certificate prints it beside the legacy CR — the bridge between
# the two numbering schemes during the transition.
_ID_OK = {"cr_number": _cr_ok, "unified_number": _unified_ok, "vat_number": _vat_ok}


def _well_formed_ids(a: DetectedAttachment, keys: tuple[str, ...]) -> dict[str, str]:
    return {k: a.fields[k] for k in keys if a.fields.get(k) and _ID_OK[k](a.fields[k])}


@check("attachment_identity_consistent")
def attachment_identity_consistent(claim: Claim, params: dict) -> CheckOutcome:
    """Every CR / VAT number printed across the vendor-file documents must be
    ONE number: a certificate carrying a different registration belongs to a
    different establishment — wrongly filed, or wrongly read."""
    ids = ("cr_number", "unified_number", "vat_number")
    printed = [(a, ok) for a in claim.documents.detected_attachments if (ok := _well_formed_ids(a, ids))]
    evidence: dict = {"vendor_file": [_doc_entry(a, **ok) for a, ok in printed]}
    problems_en: list[str] = []
    problems_ar: list[str] = []
    soft: list[bool] = []
    compared = False
    for fkey, lab_en, lab_ar in (
        ("cr_number", "CR number", "رقم السجل التجاري"),
        ("unified_number", "Unified national number", "الرقم الوطني الموحد"),
        ("vat_number", "VAT number", "الرقم الضريبي"),
    ):
        vals = [(a, ok[fkey]) for a, ok in printed if fkey in ok]
        if len(vals) < 2:
            continue
        compared = True
        distinct = sorted({_ident_key(v) for _, v in vals})
        if len(distinct) > 1:
            # Every distinct pair one slip apart, and some value its own page
            # could not confirm: a reading to check, not a second establishment.
            slips = all(_ident_tier(x, y) == "slip" for i, x in enumerate(distinct) for y in distinct[i + 1 :])
            soft.append(slips and any(_unconfirmed(a, fkey) for a, _ in vals))
            listing_en = "; ".join(f"{_att_label(a)[0]}: {v}" for a, v in vals)
            listing_ar = "؛ ".join(f"{_att_label(a)[1]}: {v}" for a, v in vals)
            problems_en.append(f"{lab_en} differs across the filed documents ({listing_en})" + (f" — {_SOFT_EN}" if soft[-1] else ""))
            problems_ar.append(f"{lab_ar} يختلف بين المستندات المرفقة ({listing_ar})" + (f" — {_SOFT_AR}" if soft[-1] else ""))
    if not compared:
        return CheckOutcome(
            ok=None,
            detail_en="No identifier printed on two documents to cross-check.",
            detail_ar="لا يوجد رقم هوية مطبوع على مستندين لإجراء المطابقة.",
        )
    ok = not problems_en
    return CheckOutcome(
        ok=ok,
        detail_en=("; ".join(problems_en) + ".") if problems_en else "CR and VAT numbers agree across every document that prints them.",
        detail_ar=("؛ ".join(problems_ar) + ".") if problems_ar else "رقم السجل التجاري والرقم الضريبي متطابقان في كل المستندات التي تطبعهما.",
        evidence=evidence,
        severity_override=Severity.warn if problems_en and all(soft) else None,
    )


@check("attachment_vat_matches_invoice")
def attachment_vat_matches_invoice(claim: Claim, params: dict) -> CheckOutcome:
    """The VAT number on the vendor's certificates vs the seller VAT number
    on the tax invoice — the biller must be the establishment in the vendor
    file (the invoice face itself is QR-cross-checked at intake)."""
    inv = claim.documents.invoice
    vals = [(a, a.fields["vat_number"]) for a in claim.documents.detected_attachments if _well_formed_ids(a, ("vat_number",))]
    if inv is None or not inv.seller_vat_number or not vals:
        return CheckOutcome(
            ok=None,
            detail_en="No VAT number on both sides to compare.",
            detail_ar="لا يوجد رقم ضريبي في الطرفين للمقارنة.",
        )
    inv_key = _ident_key(inv.seller_vat_number)
    off = [(a, v) for a, v in vals if _ident_key(v) != inv_key]
    ok = not off
    listing_en = "; ".join(f"{_att_label(a)[0]}: {v}" for a, v in off)
    listing_ar = "؛ ".join(f"{_att_label(a)[1]}: {v}" for a, v in off)
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"Invoice seller VAT {inv.seller_vat_number} matches the vendor-file documents."
            if ok
            else f"Invoice seller VAT {inv.seller_vat_number} differs from the vendor file ({listing_en}) — the biller may not be the establishment on file."
        ),
        detail_ar=(
            f"الرقم الضريبي في الفاتورة {inv.seller_vat_number} يطابق مستندات ملف المورد."
            if ok
            else f"الرقم الضريبي في الفاتورة {inv.seller_vat_number} يختلف عن ملف المورد ({listing_ar}) — قد لا يكون مُصدر الفاتورة هو المنشأة المسجلة."
        ),
        evidence={"invoice": inv.seller_vat_number, "vendor_file": [_doc_entry(a, vat_number=v) for a, v in vals]},
    )


@check("attachment_vendor_name_consistent")
def attachment_vendor_name_consistent(claim: Claim, params: dict) -> CheckOutcome:
    """The establishment name across the vendor file vs the claim header and
    the invoice. Arabic legal names legitimately print with and without
    suffixes (…المحدودة), so containment counts as agreement — and a
    disagreement routes to a human (warn), never an automatic accusation."""
    entries: list[tuple[str, str, str]] = []
    evidence: dict = {}
    if claim.vendor_name_ar:
        entries.append(("claim form", "نموذج المطالبة", claim.vendor_name_ar))
        evidence["claim"] = claim.vendor_name_ar
    inv = claim.documents.invoice
    if inv is not None and inv.seller_name_ar:
        entries.append(("invoice", "الفاتورة", inv.seller_name_ar))
        evidence["invoice"] = inv.seller_name_ar
    docs: list[dict] = []
    for a in claim.documents.detected_attachments:
        name = a.fields.get("vendor_name_ar", "")
        if name:
            en, ar = _att_label(a)
            entries.append((en, ar, name))
            docs.append(_doc_entry(a, vendor_name_ar=name))
    if docs:
        evidence["vendor_file"] = docs
    keyed = [(en, ar, n, _name_key(n)) for en, ar, n in entries if _name_key(n)]
    if len(keyed) < 2:
        return CheckOutcome(
            ok=None,
            detail_en="Fewer than two vendor names to compare.",
            detail_ar="لا يوجد اسمان للمنشأة لإجراء المقارنة.",
        )
    base_en, base_ar, base_name, base_key = keyed[0]
    off = [(en, ar, n) for en, ar, n, k in keyed[1:] if not (k == base_key or k in base_key or base_key in k)]
    ok = not off
    listing_en = "; ".join(f"{en}: '{n}'" for en, _, n in off)
    listing_ar = "؛ ".join(f"{ar}: '{n}'" for _, ar, n in off)
    return CheckOutcome(
        ok=ok,
        detail_en=(
            f"Vendor name consistent across the file ('{base_name}')."
            if ok
            else f"The {base_en} names '{base_name}', but not every document agrees ({listing_en})."
        ),
        detail_ar=(
            f"اسم المنشأة متسق عبر الملف ('{base_name}')."
            if ok
            else f"الاسم في {base_ar} هو '{base_name}' ولا تتفق معه بعض المستندات ({listing_ar})."
        ),
        evidence=evidence,
    )


@check("attachment_id_formats")
def attachment_id_formats(claim: Claim, params: dict) -> CheckOutcome:
    """A CR number that is not 10 digits, or a VAT number that is not a valid
    15-digit ZATCA number, is most likely a misread — a digit dropped or
    invented somewhere between the page and the record. Warn and point at the
    document rather than let a falsely attributed number stand. The CR
    certificate is the one document whose point IS the CR number: none read
    from it (the reader dropped a malformed one) is the same warning."""
    problems_en: list[str] = []
    problems_ar: list[str] = []
    docs: list[dict] = []
    seen = False
    for a in claim.documents.detected_attachments:
        en, ar = _att_label(a)
        bad: dict[str, str] = {}
        cr = a.fields.get("cr_number", "")
        uni = a.fields.get("unified_number", "")
        if cr:
            seen = True
            if not _cr_ok(cr):
                problems_en.append(f"{en}: CR number '{cr}' is not a 10-digit registration number")
                problems_ar.append(f"{ar}: رقم السجل التجاري '{cr}' ليس رقم سجل من 10 أرقام")
                bad["cr_number"] = cr
        if uni:
            seen = True
            if not _unified_ok(uni):
                problems_en.append(f"{en}: unified national number '{uni}' is not a 10-digit number starting with 7")
                problems_ar.append(f"{ar}: الرقم الوطني الموحد '{uni}' ليس رقماً من 10 أرقام يبدأ بـ 7")
                bad["unified_number"] = uni
        if not cr and not uni and a.doc_key == "commercial registration":
            # The 2025-format certificate prints only the unified number —
            # either identifier satisfies the CR certificate.
            seen = True
            problems_en.append(f"{en}: no CR or unified national number could be read")
            problems_ar.append(f"{ar}: لم يُقرأ منه رقم سجل تجاري أو رقم وطني موحد")
        vat = a.fields.get("vat_number", "")
        if vat:
            seen = True
            if not _vat_ok(vat):
                problems_en.append(f"{en}: VAT number '{vat}' is not a valid 15-digit ZATCA number")
                problems_ar.append(f"{ar}: الرقم الضريبي '{vat}' ليس رقماً ضريبياً نظامياً من 15 رقماً")
                bad["vat_number"] = vat
        if bad:
            docs.append(_doc_entry(a, **bad))
    evidence: dict = {"vendor_file": docs} if docs else {}
    if not seen:
        return CheckOutcome(ok=None, detail_en="No CR / VAT numbers read from the vendor file.", detail_ar="لم تُقرأ أرقام سجل أو أرقام ضريبية من ملف المورد.")
    ok = not problems_en
    return CheckOutcome(
        ok=ok,
        detail_en=("; ".join(problems_en) + ". Verify the read against the document.") if problems_en else "Every CR / VAT number read has the official format.",
        detail_ar=("؛ ".join(problems_ar) + ". تُراجع القراءة على المستند نفسه.") if problems_ar else "جميع أرقام السجل والأرقام الضريبية المقروءة بالصيغة النظامية.",
        evidence=evidence,
    )


def _certificate_dated(a: DetectedAttachment) -> date | None:
    """When a certificate was issued — the issue date, else the expiry as
    a proxy (a later expiry is a later issue); None when neither parses
    (Hijri-printed, or not printed at all)."""
    for key in ("issue_date", "expiry_date"):
        d = _parse_date(a.fields.get(key, ""))
        if d is not None and d.year >= 1900:
            return d
    return None


def newest_certificates(dets: list[DetectedAttachment], watch: list[str]) -> tuple[list[DetectedAttachment], list[DetectedAttachment]]:
    """Of several certificates of one kind — the vendor files this year's
    zakat certificate beside last year's, or a 2025-format CR beside the
    old regional one — only the newest is the vendor's current certificate;
    the others are superseded, not expired. Newest by issue date (expiry as
    the proxy); an undated copy ranks below every dated one and, alone, is
    the current one for want of better. Returns (current, superseded)."""
    by_kind: dict[str, list[DetectedAttachment]] = {}
    for a in dets:
        if a.doc_key in watch:
            by_kind.setdefault(a.doc_key, []).append(a)
    current: list[DetectedAttachment] = []
    superseded: list[DetectedAttachment] = []
    for copies in by_kind.values():
        ranked = sorted(copies, key=lambda a: _certificate_dated(a) or date.min, reverse=True)
        current.append(ranked[0])
        superseded.extend(ranked[1:])
    return current, superseded


@check("attachment_certificates_valid")
def attachment_certificates_valid(claim: Claim, params: dict) -> CheckOutcome:
    """Zakat / GOSI / CR validity at the claim date — Finance acts on this
    package later, and an expired certificate bounces it. The comparison is
    date maths in code (the reader only lifts what is printed); an expiry
    printed in Hijri is left to the human eye, never miscompared. Several
    certificates of one kind: the newest is judged, the older copies are
    listed as superseded — a vendor filing this year's certificate beside
    last year's has not filed an expired one."""
    watch = [str(d) for d in params.get("documents", ["commercial registration", "zakat certificate", "gosi certificate"])]
    ref = _parse_date(claim.claim_date) or date.today()
    expired: list[tuple[str, str, str, bool]] = []  # label_en, label_ar, iso, unconfirmed
    evidence: dict = {"as_of": ref.isoformat(), "vendor_file": []}
    seen = False
    current, superseded = newest_certificates(claim.documents.detected_attachments, watch)
    for a in superseded:
        dated = _certificate_dated(a)
        evidence.setdefault("superseded", []).append(
            _doc_entry(a, **({"dated": dated.isoformat()} if dated else {}), **({"expiry_date": a.fields["expiry_date"]} if a.fields.get("expiry_date") else {}))
        )
    for a in current:
        printed = a.fields.get("expiry_date", "")
        d = _parse_date(printed) if printed else None
        if a.doc_key == "commercial registration" and not printed and a.fields.get("unified_number"):
            # The 2025-format certificate (unified number, no expiry printed:
            # the register no longer expires) is current as filed.
            seen = True
            evidence["vendor_file"].append(_doc_entry(a, unified_number=a.fields["unified_number"], **({"issue_date": a.fields["issue_date"]} if a.fields.get("issue_date") else {})))
            continue
        if d is None or d.year < 1900:  # not printed, unparseable, or Hijri-printed
            continue
        seen = True
        evidence["vendor_file"].append(_doc_entry(a, expiry_date=d.isoformat()))
        if d < ref:
            en, ar = _att_label(a)
            expired.append((en, ar, d.isoformat(), _unconfirmed(a, "expiry_date")))
    if not seen:
        return CheckOutcome(
            ok=None,
            detail_en="No comparable (Gregorian) expiry dates read from the certificates.",
            detail_ar="لا توجد تواريخ انتهاء ميلادية قابلة للمقارنة في الشهادات.",
        )
    ok = not expired
    # An expiry the certificate's own page (text layer / OCR) did not confirm
    # is a reading to check before Finance bounces the package on it.
    soft = bool(expired) and all(u for *_, u in expired)
    unread_en = " (the expiry read could not be confirmed on the page — check the certificate)" if soft else ""
    unread_ar = " (لم تتأكد قراءة تاريخ الانتهاء من الصفحة — راجع الشهادة)" if soft else ""
    listing_en = "; ".join(f"{en} expired {iso}" for en, _, iso, _ in expired)
    listing_ar = "؛ ".join(f"{ar} منتهية منذ {iso}" for _, ar, iso, _ in expired)
    older_en = older_ar = ""
    if superseded:
        older_en = " Older copies on file were superseded by the newest of their kind: " + "; ".join(f"{_att_label(a)[0]}" for a in superseded) + "."
        older_ar = " نُسخ أقدم في الملف حلّت محلها الأحدث من نوعها: " + "؛ ".join(f"{_att_label(a)[1]}" for a in superseded) + "."
    return CheckOutcome(
        ok=ok,
        detail_en=(f"All certificates valid as of {ref.isoformat()}." if ok else f"{listing_en} — as of the claim date {ref.isoformat()}{unread_en}.") + older_en,
        detail_ar=(f"جميع الشهادات سارية حتى {ref.isoformat()}." if ok else f"{listing_ar} — بتاريخ المطالبة {ref.isoformat()}{unread_ar}.") + older_ar,
        evidence=evidence,
        severity_override=Severity.warn if soft else None,
    )


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------


def run_rulepack(gate_id: str, rulepack_file: str, claim: Claim) -> GateRun:
    spec = yaml.safe_load((RULEPACK_DIR / rulepack_file).read_text(encoding="utf-8"))
    findings: list[Finding] = []
    for rule in spec.get("rules", []):
        fn = CHECKS.get(rule["check"])
        if fn is None:  # rulepack references a check not implemented yet
            continue
        outcome = fn(claim, rule.get("params", {}))
        if outcome.ok is None:
            continue
        if outcome.ok:
            severity = Severity.ok
        else:
            severity = outcome.severity_override or Severity(rule.get("severity", "fail"))
        findings.append(
            Finding(
                rule_id=rule["id"],
                gate=gate_id,
                severity=severity,
                title_en=rule["title_en"],
                title_ar=rule["title_ar"],
                detail_en=outcome.detail_en,
                detail_ar=outcome.detail_ar,
                source=RuleSource(**rule.get("source", {"doc": "unspecified"})),
                evidence=outcome.evidence,
            )
        )
    worst = Severity.ok
    for f in findings:
        if f.severity is Severity.fail:
            worst = Severity.fail
            break
        if f.severity is Severity.warn:
            worst = Severity.warn
    return GateRun(gate=gate_id, severity=worst, findings=findings)
