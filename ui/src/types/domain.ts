export type ClaimType = "periodic" | "first" | "final"
/** Decides the acceptance document: goods -> goods receipt, works -> COC. */
export type ContractKind = "goods" | "works"
export type Severity = "ok" | "warn" | "fail"
export type Verdict = "approve" | "reject" | "needs_human"

export interface Stage {
  id: string
  order: number
  title_en: string
  title_ar: string
  desc_en: string
  desc_ar: string
}

export interface ClaimFile {
  path: string
  doc_type: string // invoice | contract_boq | change_order | coc | delivery_note | other
}

export interface Claim {
  id: string
  po_no: string
  project_no: string
  project_name_ar: string
  project_name_en: string
  vendor_account: string
  vendor_name_ar: string
  vendor_name_en: string
  contract_value: number // as the reviewer typed it — D365's figure, VAT-inclusive on the client's claims; the rules settle the basis against the contract document
  contract_kind: ContractKind
  contract_end_date: string // contractual completion / delivery date
  claim_amount_base: number
  vat_amount: number
  claim_amount_total: number
  invoice_no: string
  payment_no: number
  claim_type: ClaimType
  claim_date: string
  cumulative_prior: number // disbursed before this claim (base, excl. VAT)
  prior_payment_count: number
  status_ar: string
  source_files: ClaimFile[]
  documents: ClaimDocuments
  origin: "erp" | "submitted"
  /** Guided-review annotations, filled by the API from the progress store. */
  review_step: number // 0 = not started, 1-5 = at that wizard step, 6 = completed
  latest_verdict: Verdict | null
  contract_read: ContractValueRead | null // the latest run's read of the contract value, both sides of VAT; null until a run read the contract
}

/** The contract document's value on both sides of VAT as the latest run read
 *  it — shown beside the typed header figure so one number never stands alone. */
export interface ContractValueRead {
  value_base: number
  value_with_vat: number
  value_base_derived: boolean // the contract printed ONE VAT-inclusive figure; the base is that ÷ 1.15
  source_file?: string
  page?: number
}

export interface InvoiceLine {
  item_code: string
  description_ar: string
  unit_price: number
  quantity: number
  amount: number
  page?: number // 1-based page the line was read from; 0/undefined = unknown
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

export interface InvoiceDoc {
  invoice_no: string
  invoice_date: string
  seller_name_ar: string
  seller_vat_number: string
  total_with_vat: number
  vat_amount: number
  vat_exempt: boolean
  qr_payload: string
  lines: InvoiceLine[]
  page?: number // page carrying the invoice header
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

export interface CocDoc {
  coc_no: string
  coc_date: string
  claim_amount: number // إجمالي المطالبة (incl. VAT)
  claim_net?: number // قيمة المطالبة الحالية (excl. VAT); 0 = not printed
  vat_amount?: number
  invoice_ref?: string // رقم المطالبة المالية
  payment_no?: number // ترتيب الدفعة as a number; 0 = not printed
  claim_type?: string // "periodic" | "final" | ""
  contract_no?: string
  contract_start_date?: string
  contract_end_date?: string
  contract_value_with_vat?: number
  change_order_value?: number // قيمة طلب التغيير as printed; 0 = not printed (or "no change" — the rule tells them apart)
  final_contract_value_with_vat?: number // قيمة العقد النهائية (شامل الضريبة); 0 = not printed
  award_letter_no?: string
  site_handover_date?: string
  has_delay: boolean | null
  has_stoppage: boolean | null
  has_observations: boolean | null
  delay_days: number
  page?: number
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

export interface BoqLine {
  item_code: string
  description_ar: string
  description_en: string
  unit: string
  unit_price: number
  quantity: number
  page?: number // 1-based page of the contract/BoQ the row sits on
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

export interface ReceiptLine {
  item_code: string
  description_ar: string
  quantity: number
  page?: number
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

/** إيصال استلام المنتجات — the D365 product receipt (procedure step 5). */
export interface ReceiptDoc {
  receipt_no: string
  receipt_date: string
  lines: ReceiptLine[]
  page?: number
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

/** One penalty clause as PRINTED in the contract — the contract's TERMS, not
 *  the ERP record of penalties imposed. text_ar/page anchor the evidence
 *  viewer on the clause. */
export interface PenaltyTerm {
  kind: string // delay | other
  rate_percent: number
  per: string // day | week | "" (flat / cap-style)
  basis: string
  cap_percent: number
  text_ar: string
  ref: string
  page: number // 1-based page of the contract document; 0 = unknown
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

/** Contract/PO header as extracted from the contract document. */
/** The contract's duration clause as printed (مدة العقد [18] شهر من تاريخ
 *  إشعار البدء) — the term the end date is computed from when the contract
 *  prints no calendar end date. */
export interface ContractTerm {
  text_ar: string
  months: number
  days: number
  runs_from: "commencement" | "site_handover" | "signing" | ""
  ref: string
  page?: number
  source_file?: string
}

/** How an end date no document prints was computed: the term clause added
 *  to a dated event (the commencement minutes, the site handover, signing). */
export interface EndDateDerivation {
  anchor: string // commencement_date | site_handover_date | signing_date
  anchor_date: string
  anchor_document: string
  anchor_file: string
  anchor_page: number
  months: number
  days: number
  by: "term" | "model"
}

export interface ContractDoc {
  contract_no: string
  start_date: string
  end_date: string
  value_base: number // excl. VAT — printed, or derived (see value_base_derived)
  value_with_vat?: number // as printed incl. VAT; 0 = not printed
  value_base_derived?: boolean // the contract printed one VAT-inclusive figure; the base is that ÷ 1.15
  penalty_terms: PenaltyTerm[]
  term?: ContractTerm | null
  end_date_derived?: EndDateDerivation | null // set when end_date was computed, never when printed
  page?: number // page carrying the contract header (number, dates, value)
  source_file?: string // staged file the value was read from (a claim may hold several contract/BoQ files)
}

/** What one contract/BoQ read yields for the step-2 suggestions. */
export interface ContractExtract {
  boq: BoqLine[]
  contract: ContractDoc | null
}

/** أمر التغيير — an approved change order on the contract, as printed in the
 *  uploaded letter: amounts are POSITIVE, `direction` carries the sign; an
 *  extension-only order has a new_end_date and no amount. */
export interface ChangeOrderDoc {
  co_no: string
  co_date: string
  contract_no: string
  po_no: string
  direction: "increase" | "decrease" | ""
  amount_base: number // excl. VAT; 0 = not printed
  amount_with_vat: number // incl. VAT; 0 = not printed
  new_contract_value_base: number
  new_contract_value_with_vat: number
  new_end_date: string
  subject_ar: string
  page?: number // 1-based page of the change-order document
  source_file?: string // staged file the order was read from (one letter may carry several)
}

/** /api/extract/change_order result. An empty list with a looks_like means
 *  the reader ran fine but the pages hold no change order — looks_like names
 *  what they resembled ("invoice" | "contract" | "coc" | "receipt" | "unknown"). */
export interface ChangeOrderExtract {
  change_orders: ChangeOrderDoc[]
  looks_like: string
}

export interface Penalty {
  reason_ar: string
  amount: number
  date: string
}

/** One vendor-file document as identified by the agent at the pre-finance
 *  gate, with the identity fields it printed (CR number, VAT number, ...). */
export interface DetectedAttachment {
  file_name: string
  doc_key: string // a required-attachment key, or "other"
  fields: Record<string, string>
  page?: number // page the identity fields were read from
}

/** /api/extract/invoice result. is_invoice=false means the reader ran fine
 *  but found no invoice in the pages; looks_like then names what the document
 *  resembled ("contract" | "coc" | "receipt" | "unknown"). */
export interface InvoiceExtract {
  invoice: InvoiceDoc | null
  is_invoice: boolean
  looks_like: string
}

export interface ClaimDocuments {
  invoice: InvoiceDoc | null
  coc: CocDoc | null
  receipt: ReceiptDoc | null
  boq: BoqLine[]
  contract: ContractDoc | null
  change_orders: ChangeOrderDoc[] // approved change orders filed at step 2; empty = none
  penalties: Penalty[]
  attachments: string[]
  detected_attachments: DetectedAttachment[]
}

export interface QrField {
  key: string
  label_en: string
  label_ar: string
  value: string
  expected: string
  match: boolean | null
}

export interface QrSummary {
  present: boolean
  valid_tlv: boolean
  error: string
  fields: QrField[]
  phase2_status: string
  phase2_problems: string[]
  phase2_notes: string[]
  has_stamp: boolean
}

export interface RuleSource {
  doc: string
  ref: string
}

export interface Finding {
  rule_id: string
  gate: string
  severity: Severity
  title_en: string
  title_ar: string
  detail_en: string
  detail_ar: string
  source: RuleSource
  evidence: Record<string, unknown>
}

export interface GateRun {
  gate: string
  severity: Severity
  findings: Finding[]
}

export interface RunResult {
  claim_id: string
  gates: GateRun[]
  verdict: Verdict
  rationale_en: string
  rationale_ar: string
  extracted: ClaimDocuments | null
  qr: QrSummary | null
}
