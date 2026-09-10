"""Domain models for a vendor claim (مطالبة) and its integrity review.

Deliberately ROLE-AGNOSTIC: the flow is modeled as review gates (stages), not
as job titles. The client's procedure (SP-01-04-05-02) and their recorded
walkthrough contradict each other on who creates/approves the COC, so gates
carry no owner until the client clarifies. A `role` can be attached to a gate
later without touching the pipeline.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class ClaimType(str, Enum):
    periodic = "periodic"  # مستخلص دوري / جاري
    first = "first"  # دفعة أولى
    final = "final"  # مستخلص نهائي / دفعة نهائية


class ContractKind(str, Enum):
    """Decides which document evidences acceptance — the middle of the
    three-way match. Goods: the goods/product receipt. Works/projects: the
    Certificate of Completion (محضر الإنجاز). One acceptance document per
    contract kind; the ERP receipt posting is a cross-check, never a second
    acceptance."""

    goods = "goods"  # توريد
    works = "works"  # مشروع / أعمال / مخرجات


class Severity(str, Enum):
    ok = "ok"
    warn = "warn"
    fail = "fail"


class Verdict(str, Enum):
    approve = "approve"
    reject = "reject"
    needs_human = "needs_human"


class RuleSource(BaseModel):
    """Where a rule comes from — every finding cites its normative source.

    This citation trail is the audit-defensibility story: the year-end internal
    reviewer can trace each check to procedure, law, ZATCA spec, contract, or
    the client policy (POC-P01, not yet provided).
    """

    doc: str  # e.g. "SP-01-04-05-02", "ZATCA e-invoicing", "POC-P01", "contract"
    ref: str = ""  # step / article / clause


class BoqLine(BaseModel):
    item_code: str
    description_ar: str
    description_en: str = ""
    unit: str = ""
    unit_price: float
    quantity: float
    page: int = 0  # 1-based page of the contract/BoQ document the line sits on; 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


def is_deduction_line(line) -> bool:
    """An invoice line billing NEGATIVE work — استقطاع الدفعة المقدمة
    (advance-payment recovery), a retention, a credit. These are payment
    adjustments, not BoQ items: no contract prices negative work, so such a
    line must never be matched to a BoQ row — even when its printed serial
    number coincides with a real BoQ code (fielded on VRM-900005: row "5",
    استقطاع 10% من الدفعة المقدمة, qty -1, collided with BoQ item 5)."""
    return float(getattr(line, "quantity", 0) or 0) < 0 or float(getattr(line, "amount", 0) or 0) < 0


class InvoiceLine(BaseModel):
    item_code: str
    description_ar: str
    unit_price: float
    quantity: float
    amount: float
    page: int = 0  # 1-based page of the invoice the line sits on; 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


class InvoiceDoc(BaseModel):
    """The vendor's tax invoice as extracted (mock: seeded; real: CU/LLM)."""

    invoice_no: str
    invoice_date: str = ""
    seller_name_ar: str = ""
    seller_vat_number: str = ""
    total_with_vat: float = 0.0
    vat_amount: float = 0.0
    vat_exempt: bool = False
    qr_payload: str = ""  # base64 TLV from the printed QR; "" = no QR found
    lines: list[InvoiceLine] = Field(default_factory=list)
    page: int = 0  # 1-based page carrying the invoice header (number, totals); 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


class CocDoc(BaseModel):
    """محضر الإنجاز (Certificate of Completion) as printed by the client's
    VRM module in D365 (a custom SDB report, not a standard F&O document).
    Beyond the number/date/total and the three declarations, the print
    restates the claim (invoice ref, payment ordinal, net + VAT), the
    contract (number, dates, value incl. VAT) and the award letter — every
    one of them generated from vendor input, hence every one cross-checked."""

    coc_no: str = ""
    coc_date: str = ""
    claim_amount: float = 0.0  # إجمالي المطالبة (incl. VAT)
    claim_net: float = 0.0  # قيمة المطالبة الحالية (excl. VAT); 0 = not printed
    vat_amount: float = 0.0  # مبلغ الضريبة; 0 = not printed
    invoice_ref: str = ""  # رقم المطالبة المالية — the invoice / claim number the COC was issued for
    payment_no: int = 0  # ترتيب الدفعة الحالية as an ordinal number (الدفعة السابعة = 7); 0 = not printed
    claim_type: str = ""  # نوع المستخلص as printed: "periodic" | "final" | ""
    contract_no: str = ""  # رقم التعميد / العقد
    contract_start_date: str = ""  # تاريخ التعميد / العقد
    contract_end_date: str = ""  # تاريخ نهاية التعميد / العقد
    contract_value_with_vat: float = 0.0  # قيمة التعميد / العقد (شامل الضريبة); 0 = not printed
    award_letter_no: str = ""  # رقم خطاب الترسية
    site_handover_date: str = ""  # تاريخ محضر تسليم الموقع / بداية الخدمة
    # The two change-order fields the D365 print carries: the value of the
    # change request(s) logged against the contract and the contract value
    # after them. 0 = not printed (a COC created before the change order was
    # logged prints 0.00 and a stale final value — the client's reported
    # failure, checked by three_way.coc_change_order).
    change_order_value: float = 0.0  # قيمة طلب التغيير as printed (VAT basis unknown — see the rule)
    final_contract_value_with_vat: float = 0.0  # قيمة العقد النهائية (شامل الضريبة)
    has_delay: bool | None = None  # هل هناك تأخير في تنفيذ الأعمال؟
    has_stoppage: bool | None = None  # هل يوجد إيقاف و إعادة استئناف؟
    has_observations: bool | None = None  # هل هناك ملاحظات على التنفيذ؟
    delay_days: int = 0
    page: int = 0  # 1-based page carrying the COC header; 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


_VAT_RATE = 0.15


class ChangeOrderDoc(BaseModel):
    """أمر التغيير (change order) as printed — an approved letter / order
    amending the contract: more or less work (زيادة / تخفيض), a new
    contract value, sometimes a new end date. Uploaded by the reviewer
    (we have no D365 access to the change-requests log), it is the yardstick
    the COC's printed change-order fields are measured against, and it
    amends the ceiling every progress-payment check runs on.

    ``amount_base`` / ``amount_with_vat`` are POSITIVE as printed; the
    ``direction`` carries the sign. 0 = not printed. A change order that only
    extends the term carries ``new_end_date`` and no amount."""

    co_no: str = ""  # رقم أمر التغيير
    co_date: str = ""
    contract_no: str = ""  # the contract / award the order amends, as printed
    po_no: str = ""  # the purchase order it references, as printed
    direction: str = ""  # "increase" | "decrease" | ""
    amount_base: float = 0.0  # change value EXCLUDING VAT, positive; 0 = not printed
    amount_with_vat: float = 0.0  # change value INCLUDING VAT, positive; 0 = not printed
    new_contract_value_base: float = 0.0  # contract value after the change, excl. VAT; 0 = not printed
    new_contract_value_with_vat: float = 0.0  # contract value after the change, incl. VAT; 0 = not printed
    new_end_date: str = ""  # the extended completion date, when the order extends the term
    subject_ar: str = ""  # موضوع أمر التغيير, verbatim
    page: int = 0  # 1-based page of the change-order document; 0 = unknown
    source_file: str = ""  # staged file name the order was read from (one file may carry several orders)

    def _sign(self) -> float:
        return -1.0 if self.direction == "decrease" else 1.0

    def base_value(self) -> float:
        """The change value excl. VAT (derived from the incl-VAT figure at the
        statutory 15% when only that one is printed); 0 = not readable."""
        if self.amount_base > 0:
            return self.amount_base
        return round(self.amount_with_vat / (1 + _VAT_RATE), 2) if self.amount_with_vat > 0 else 0.0

    def with_vat_value(self) -> float:
        if self.amount_with_vat > 0:
            return self.amount_with_vat
        return round(self.amount_base * (1 + _VAT_RATE), 2) if self.amount_base > 0 else 0.0

    def signed_base(self) -> float:
        """The change value excl. VAT with its sign: negative for a decrease."""
        return self._sign() * self.base_value()

    def signed_with_vat(self) -> float:
        return self._sign() * self.with_vat_value()


class ReceiptLine(BaseModel):
    item_code: str
    description_ar: str = ""
    quantity: float  # quantity accepted for this claim period
    page: int = 0  # 1-based page of the delivery note the line sits on; 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


class ReceiptDoc(BaseModel):
    """إيصال استلام المنتجات — the D365 product receipt the procedure posts at
    SPM-PM01 §9.3 step 5. The middle document of the three-way match:
    contract/BoQ (agreed) ↔ receipt (received) ↔ invoice (billed)."""

    receipt_no: str = ""
    receipt_date: str = ""
    lines: list[ReceiptLine] = Field(default_factory=list)
    page: int = 0  # 1-based page carrying the receipt header; 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


class PenaltyTerm(BaseModel):
    """One penalty clause as PRINTED in the contract — extracted, never invented.

    Distinct from ``Penalty`` (the ERP record of penalties actually imposed):
    these are the contract's TERMS, the yardstick the final check measures the
    penalty record against. ``text_ar`` keeps the verbatim clause fragment so
    the UI can locate the evidence on the contract page."""

    kind: str = "delay"  # delay | other
    rate_percent: float = 0.0  # printed rate, e.g. 10.0 for "(10%)"
    per: str = ""  # day | week | "" (flat / cap-style, no time unit printed)
    basis: str = ""  # what the percentage applies to, as printed
    cap_percent: float = 0.0  # overall ceiling; 0 = none printed
    text_ar: str = ""  # verbatim clause fragment (evidence anchor)
    ref: str = ""  # article / clause number as printed, e.g. "٣.٣.١"
    page: int = 0  # 1-based page of the contract document; 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


class ContractTerm(BaseModel):
    """The contract's DURATION clause as printed (مدة العقد: [18] شهر ميلادي
    من تاريخ إشعار البدء) — the term the end date is computed from when the
    contract prints no calendar end date. ``text_ar`` keeps the verbatim
    fragment so the evidence viewer can land on the clause."""

    text_ar: str = ""
    months: int = 0
    days: int = 0
    runs_from: str = ""  # commencement | site_handover | signing | "" (not stated)
    ref: str = ""  # article / clause number as printed
    page: int = 0
    source_file: str = ""


class EndDateDerivation(BaseModel):
    """How a contract end date that is NOT printed was computed: the term
    clause (``ContractDoc.term``) added to a dated anchor event read from a
    document in the claim. Absent when the end date was read off a page. The
    rules cite it in evidence so the reviewer can trace a date no document
    prints to the clause and the minutes it comes from."""

    anchor: str = ""  # commencement_date | site_handover_date | signing_date
    anchor_date: str = ""  # ISO
    anchor_document: str = ""  # doc key / type of the file the anchor was read from (coc, contract, work commencement)
    anchor_file: str = ""
    anchor_page: int = 0
    months: int = 0
    days: int = 0
    by: str = "term"  # term = anchor + ContractDoc.term; model = the reconcile model's stated basis, verified


class ContractValueRead(BaseModel):
    """The contract document's value on both sides of VAT, as the latest run
    read it — the guided-review annotation the header and list screens show
    beside the figure the reviewer typed (`value_base_derived`: the contract
    printed one VAT-inclusive figure and the base is that ÷ 1.15)."""

    value_base: float = 0.0
    value_with_vat: float = 0.0
    value_base_derived: bool = False
    source_file: str = ""
    page: int = 0


class ContractDoc(BaseModel):
    """Contract header as extracted from the contract / PO document."""

    contract_no: str = ""
    start_date: str = ""
    end_date: str = ""  # contractual completion / delivery date (printed, or derived — see end_date_derived)
    value_base: float = 0.0  # contract value EXCLUDING VAT
    value_with_vat: float = 0.0  # as printed INCLUDING VAT, when the contract prints it; 0 = not printed
    # The client's contracts print ONE figure, VAT-inclusive (article 4: وتشمل
    # كافة الرسوم والضرائب بما في ذلك ضريبة القيمة المضافة); the base is then
    # computed at the statutory 15% and flagged here, never read.
    value_base_derived: bool = False
    penalty_terms: list[PenaltyTerm] = Field(default_factory=list)
    term: ContractTerm | None = None  # the duration clause, when the contract states its term as a period
    end_date_derived: EndDateDerivation | None = None  # set when end_date was computed, never when printed
    page: int = 0  # 1-based page carrying the contract header (number, dates, value); 0 = unknown
    source_file: str = ""  # staged file name the value was read from (a claim may hold several contract/BoQ files)


class Penalty(BaseModel):
    reason_ar: str
    amount: float
    date: str = ""


class ClaimFile(BaseModel):
    """A source document file as staged from the ERP attachments.

    ``path`` is relative to the project root. ``doc_type`` is a hint for the
    extractor (invoice | contract_boq | change_order | coc | delivery_note | other).
    """

    path: str
    doc_type: str = "other"


class DetectedAttachment(BaseModel):
    """One vendor-file / government document as identified at the pre-finance
    gate: GPT classifies the OCR text and lifts the identity fields (CR
    number, VAT number, reference no., dates); a filename heuristic backs it
    up so an upload never goes silently unclassified."""

    file_name: str
    doc_key: str  # a prefinance required-attachment key, or "other"
    fields: dict[str, str] = Field(default_factory=dict)  # cr_number, vat_number, ...
    page: int = 0  # 1-based page the identity fields were read from; 0 = unknown
    # Per-field witness status — "printed" / "corrected" / "unconfirmed" — for
    # every field a rule compares (extraction/attachments.WITNESSED_FIELDS):
    # whether the page's own text (text layer, or an OCR of a scan) carries
    # the digits the reader returned. Absent = unconfirmed: a one-digit
    # disagreement on such a value is a question for the reviewer, not a
    # rejection.
    witness: dict[str, str] = Field(default_factory=dict)


class ClaimDocuments(BaseModel):
    invoice: InvoiceDoc | None = None
    coc: CocDoc | None = None
    receipt: ReceiptDoc | None = None  # ERP-owned; None = not posted / not pulled
    boq: list[BoqLine] = Field(default_factory=list)
    contract: ContractDoc | None = None  # header of the contract/PO document
    # Approved change orders on the contract (أوامر التغيير), read from the
    # uploaded change-order documents; one file may carry several, several
    # files may be uploaded; de-duplicated by co_no. Empty = none filed.
    change_orders: list[ChangeOrderDoc] = Field(default_factory=list)
    penalties: list[Penalty] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)  # names as filed in ERP
    # Filled by the guided intake when the reviewer uploads the vendor-file
    # documents; ERP-sourced claims carry only the `attachments` name list.
    detected_attachments: list[DetectedAttachment] = Field(default_factory=list)


class Claim(BaseModel):
    """One مطالبة as it appears in the ERP claims list (استلام المطالبات)."""

    id: str  # VRM-XXXXXX
    po_no: str = ""
    project_no: str = ""
    project_name_ar: str = ""
    project_name_en: str = ""
    vendor_account: str = ""
    vendor_name_ar: str = ""
    vendor_name_en: str = ""
    contract_value: float = 0.0  # base, excl. VAT — same basis as BoQ line prices
    contract_kind: ContractKind = ContractKind.works  # goods -> receipt, works -> COC
    contract_end_date: str = ""  # contractual completion/delivery date (header; falls back to the contract doc)
    claim_amount_base: float = 0.0
    vat_amount: float = 0.0
    claim_amount_total: float = 0.0  # شامل الضريبة
    invoice_no: str = ""  # vendor-entered — must match the invoice document
    payment_no: int = 0  # رقم الدفعة
    claim_type: ClaimType = ClaimType.periodic  # نوع المستخلص
    claim_date: str = ""
    cumulative_prior: float = 0.0  # disbursed on this contract before this claim (base, excl. VAT)
    prior_payment_count: int = 0
    status_ar: str = "تحت الاجراء"
    source_files: list[ClaimFile] = Field(default_factory=list)
    documents: ClaimDocuments = Field(default_factory=ClaimDocuments)
    origin: str = "erp"  # "erp" = read-only D365/mock record; "submitted" = guided intake
    # Guided-review annotations, filled at the API layer from the progress/runs
    # store (never authoritative on the ERP record itself).
    review_step: int = 0  # 0 = not started, 1-5 = at that wizard step, 6 = completed
    latest_verdict: Verdict | None = None
    # The contract value as the latest run read it from the contract document,
    # so the header figure (typed as D365 states it) can be shown next to its
    # counterpart on the other side of VAT. None until a run read the contract.
    contract_read: ContractValueRead | None = None


class QrField(BaseModel):
    """One decoded ZATCA QR field next to the value it should match.

    ``expected`` comes from the invoice face (or claim form for totals);
    ``match`` is None when there is nothing to compare against.
    """

    key: str  # seller_name | vat_number | timestamp | total | vat
    label_en: str
    label_ar: str
    value: str = ""  # decoded from the QR TLV
    expected: str = ""  # invoice-face / claim value it must match
    match: bool | None = None


class QrSummary(BaseModel):
    """Deterministic decode of the invoice QR, for the evidence panel."""

    present: bool = False
    valid_tlv: bool = False
    error: str = ""
    fields: list[QrField] = Field(default_factory=list)
    phase2_status: str = ""  # valid | pseudo | invalid_signature | absent
    phase2_problems: list[str] = Field(default_factory=list)
    phase2_notes: list[str] = Field(default_factory=list)
    has_stamp: bool = False


class Finding(BaseModel):
    rule_id: str
    gate: str
    severity: Severity
    title_en: str
    title_ar: str
    detail_en: str = ""
    detail_ar: str = ""
    source: RuleSource
    evidence: dict = Field(default_factory=dict)  # values the check compared


class GateRun(BaseModel):
    gate: str
    severity: Severity  # worst finding in the gate
    findings: list[Finding] = Field(default_factory=list)


class RunResult(BaseModel):
    claim_id: str
    gates: list[GateRun] = Field(default_factory=list)
    verdict: Verdict = Verdict.needs_human
    rationale_en: str = ""
    rationale_ar: str = ""
    # What the checks actually ran on — the extracted documents and the decoded
    # QR — so the UI can show extracted fields and link evidence to the files.
    extracted: ClaimDocuments | None = None
    qr: QrSummary | None = None
