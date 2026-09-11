import { FileSearch } from "lucide-react"

import { attachmentLabel } from "@/components/AttachmentCards"
import { StatusPill } from "@/components/StatusPill"
import { usePdfViewer } from "@/components/PdfViewerContext"
import { attachmentFileIndex, docIndexFor } from "@/lib/evidence"
import { useLang } from "@/lib/i18n"
import type { Claim, ClaimDocuments, Finding } from "@/types/domain"

/** Rulepack refs are written in English shorthand ("step 1", "art. 53");
 *  render the common tokens in Arabic so the audit line reads natively. */
const REF_AR: [RegExp, string][] = [
  [/\bsteps\b/g, "الخطوات"],
  [/\bstep\b/g, "الخطوة"],
  [/\bart\.\s*/g, "المادة "],
  [/\bBoQ quantities\b/g, "كميات جدول الكميات"],
  [/\bBoQ\b/g, "جدول الكميات"],
  [/\bpayment schedule\b/g, "جدول الدفعات"],
  [/\bprogress payments\b/g, "الدفعات المرحلية"],
  [/\bfinal settlement\b/g, "التسوية النهائية"],
  [/\bpayment for executed work\b/g, "الدفع مقابل الأعمال المنفذة"],
  [/\bexemptions\b/g, "الإعفاءات"],
  [/\bTLV tags 1-5\b/g, "حقول TLV من 1 إلى 5"],
  [/\bphase-1 QR requirement\b/g, "متطلب رمز QR للمرحلة الأولى"],
  [/\bphase-2 security features, integration waves\b/g, "خصائص أمان المرحلة الثانية، موجات الربط"],
  [/\bclient-reported contradiction case\b/g, "حالة التناقض المبلغ عنها من البنك"],
  [/\bduration \/ delivery date; GTPL delay penalties\b/g, "المدة / تاريخ التسليم؛ غرامات التأخير في نظام المنافسات"],
  // no trailing \b: ")" then end-of-string is not a word boundary, so the
  // English survived in the Arabic UI (VRM-900004 card, 2026-09-07)
  [/\bpenalty clauses \(delay rate \/ ceiling\)/g, "بنود الغرامات (نسبة التأخير / الحد الأقصى)"],
  [/change order \(أمر التغيير\) — contract \/ PO reference/g, "أمر التغيير — مرجع العقد / أمر الشراء"],
  [/change orders within \+10% \/ −20% of the contract value/g, "أوامر التغيير ضمن +10٪ / −20٪ من قيمة العقد"],
  [/\bCOC fields — /g, "حقول محضر الإنجاز — "],
]

/** Normative source names as the reviewer knows them; codes stay as codes. */
const DOC_AR: Record<string, string> = {
  contract: "العقد",
  "Client rejection practice (D365)": "أسباب الرفض المعتمدة في النظام (D365)",
  "Procurement Law Exec. Regulations": "اللائحة التنفيذية لنظام المنافسات والمشتريات الحكومية",
  "VAT Implementing Regulations": "اللائحة التنفيذية لنظام ضريبة القيمة المضافة",
  "ZATCA e-invoicing": "لائحة الفوترة الإلكترونية — هيئة الزكاة والضريبة والجمارك",
  "internal audit": "المراجعة الداخلية",
  "Government Tenders and Procurement Law": "نظام المنافسات والمشتريات الحكومية",
}

function localizeDoc(doc: string): string {
  return DOC_AR[doc] ?? doc
}

function localizeRef(ref: string): string {
  return REF_AR.reduce((s, [re, ar]) => s.replace(re, ar), ref)
}

/** One rule result with its normative source — the audit-trail unit.
 *
 * Evidence renders as labelled rows instead of raw JSON; every value that
 * lives in a staged document gets a locate button that opens the embedded
 * reader and highlights the value on the page it was read from.
 */

type Leaf = { path: string[]; value: string | number | boolean | null; siblings: Record<string, unknown> }

function flatten(value: unknown, path: string[], siblings: Record<string, unknown>, out: Leaf[]): void {
  if (value === null || ["string", "number", "boolean"].includes(typeof value)) {
    out.push({ path, value: value as Leaf["value"], siblings })
    return
  }
  if (Array.isArray(value)) {
    value.forEach((item, i) => flatten(item, [...path, String(i)], siblings, out))
    return
  }
  if (typeof value === "object") {
    const obj = value as Record<string, unknown>
    for (const [k, v] of Object.entries(obj)) flatten(v, [...path, k], obj, out)
  }
}

function flattenEvidence(evidence: Record<string, unknown>): Leaf[] {
  const out: Leaf[] = []
  flatten(evidence, [], evidence, out)
  return out
}

/** Which staged document a leaf's value should be located in, if any. */
function targetDocType(gate: string, path: string[]): string | null {
  const p = path.join(".").toLowerCase()
  // Values typed into the claim form / ERP data / computed by the check —
  // nothing to open. Checked FIRST so computed figures never get a button.
  if (/(^|\.)(claim|expected|actual|missing|problems|issues|notes|cumulative|remaining|difference|payment_no|penalties|receipt|received|certified|cap_amount|cap_basis_amount|delay_days)/.test(p))
    return null
  // The amended contract figures and the change-order sums are computed
  // from the orders (their own rows carry the locate buttons).
  if (/(^|\.)(amended_contract_value|change_orders_total|increases_total|decreases_total|increase_limit|decrease_limit|already_included|basis)/.test(p))
    return null
  // The COC's printed change-order fields; the change orders themselves.
  if (/(^|\.)(coc_change|coc_final)/.test(p)) return "coc"
  if (/(^|\.)(change_order|co_|amended_end)/.test(p)) return "change_order"
  // The contract's penalty clauses, and its header values (number, value,
  // term) when a check compares other documents against it — read from the
  // contract document.
  if (p.includes("contract_penalty") || /^contract\./.test(p)) return "contract_boq"
  if (p.includes("contract_value") || p.includes("contract_end") || p.includes("boq")) return "contract_boq"
  if (p.includes("billed") || p.includes("invoice") || p.includes("qr")) return "invoice"
  if (p.includes("coc")) return "coc"
  if (p.includes("completion_date")) return "coc"
  const defaults: Record<string, string> = { intake: "invoice", final_check: "coc" }
  return defaults[gate] ?? null
}

/** Bilingual labels for evidence keys — the reviewer reads field names, not
 *  the checks' JSON. Unknown keys fall back to prettified snake_case. */
const EVIDENCE_LABELS: Record<string, { en: string; ar: string }> = {
  cumulative_base: { en: "Cumulative claimed (excl. VAT)", ar: "إجمالي المطالبات (بدون الضريبة)" },
  contract_value: { en: "Contract value (base)", ar: "قيمة العقد الأساسية" },
  remaining: { en: "Remaining contract value", ar: "المتبقي من قيمة العقد" },
  difference: { en: "Difference", ar: "الفارق" },
  expected: { en: "Expected", ar: "المتوقع" },
  actual: { en: "Actual", ar: "الفعلي" },
  claim: { en: "On the claim form", ar: "في نموذج المطالبة" },
  invoice: { en: "On the invoice", ar: "في الفاتورة" },
  boq: { en: "In the BoQ", ar: "في جدول الكميات" },
  missing: { en: "Missing", ar: "الناقص" },
  problems: { en: "Problems", ar: "الملاحظات" },
  issues: { en: "Issues", ar: "الملاحظات" },
  notes: { en: "Notes", ar: "ملاحظات" },
  error: { en: "Error", ar: "الخطأ" },
  qr_fields: { en: "QR code", ar: "رمز الاستجابة" },
  seller_name: { en: "Seller name", ar: "اسم البائع" },
  vat_number: { en: "VAT number", ar: "الرقم الضريبي" },
  timestamp: { en: "Timestamp", ar: "طابع الوقت" },
  total: { en: "Total (incl. VAT)", ar: "الإجمالي شامل الضريبة" },
  vat: { en: "VAT amount", ar: "قيمة الضريبة" },
  mismatches: { en: "BoQ mismatches", ar: "بنود مخالفة للجدول" },
  item: { en: "Item code", ar: "رقم البند" },
  issue: { en: "Issue", ar: "المخالفة" },
  payment_no: { en: "Payment no.", ar: "رقم الدفعة" },
  coc: { en: "COC amount", ar: "مبلغ محضر الإنجاز" },
  penalties_total: { en: "Recorded penalties (entered by the reviewer)", ar: "الغرامات المسجلة (إدخال المراجع)" },
  rate: { en: "Delay penalty rate", ar: "نسبة غرامة التأخير" },
  cap_basis_amount: { en: "Contract value the ceiling applies to", ar: "قيمة العقد التي يُحتسب منها الحد الأقصى" },
  coc_has_delay: { en: "COC: delay declared?", ar: "المحضر: تأخير؟" },
  coc_has_stoppage: { en: "COC: stoppage declared?", ar: "المحضر: إيقاف؟" },
  coc_has_observations: { en: "COC: observations declared?", ar: "المحضر: ملاحظات؟" },
  receipt_no: { en: "Product receipt no.", ar: "رقم إيصال الاستلام" },
  receipt_date: { en: "Receipt date", ar: "تاريخ الإيصال" },
  lines: { en: "Lines", ar: "البنود" },
  billed: { en: "Billed qty", ar: "الكمية المفوترة" },
  received: { en: "Received qty", ar: "الكمية المستلمة" },
  boq_qty: { en: "BoQ qty", ar: "الكمية في الجدول" },
  claimed_base: { en: "Claimed (excl. VAT)", ar: "المطالبة (بدون الضريبة)" },
  contract_end: { en: "Contract end date", ar: "تاريخ نهاية العقد" },
  completion_date: { en: "Acceptance date", ar: "تاريخ الاستلام" },
  delay_days: { en: "Delay (days)", ar: "التأخير (أيام)" },
  coc_no: { en: "COC no.", ar: "رقم محضر الإنجاز" },
  coc_ref: { en: "COC: claim / invoice ref.", ar: "المحضر: رقم المطالبة المالية" },
  coc_net: { en: "COC: net (excl. VAT)", ar: "المحضر: المبلغ قبل الضريبة" },
  invoice_net: { en: "Invoice: net (excl. VAT)", ar: "الفاتورة: المبلغ قبل الضريبة" },
  coc_vat: { en: "COC: VAT", ar: "المحضر: الضريبة" },
  invoice_vat: { en: "Invoice: VAT", ar: "الفاتورة: الضريبة" },
  coc_payment: { en: "COC: payment no.", ar: "المحضر: ترتيب الدفعة" },
  claim_payment_no: { en: "Claim: payment no.", ar: "المطالبة: رقم الدفعة" },
  coc_claim_type: { en: "COC: claim type", ar: "المحضر: نوع المستخلص" },
  coc_value_with_vat: { en: "COC: contract value (incl. VAT)", ar: "المحضر: قيمة العقد شامل الضريبة" },
  contract_value_with_vat: { en: "Contract value (incl. VAT)", ar: "قيمة العقد شامل الضريبة" },
  coc_end_date: { en: "COC: contract end date", ar: "المحضر: تاريخ نهاية العقد" },
  coc_award_letter: { en: "COC: award letter no.", ar: "المحضر: رقم خطاب الترسية" },
  award_letter: { en: "Filed award letter no.", ar: "رقم خطاب الترسية المرفق" },
  coc_date: { en: "COC date", ar: "تاريخ محضر الإنجاز" },
  claim_type: { en: "Claim type", ar: "نوع المستخلص" },
  remaining_after_claim: { en: "Remaining after this claim", ar: "المتبقي بعد هذه المطالبة" },
  prior_payment_count: { en: "Prior payments", ar: "الدفعات السابقة" },
  certified_value: { en: "Value of received work", ar: "قيمة الأعمال المستلمة" },
  contract_penalty: { en: "Contract penalty clause", ar: "بند الغرامات في العقد" },
  rate_percent: { en: "Delay penalty rate", ar: "نسبة غرامة التأخير" },
  per: { en: "Per", ar: "لكل" },
  basis: { en: "Applied to", ar: "تُحتسب من" },
  cap_percent: { en: "Penalty ceiling", ar: "الحد الأقصى للغرامات" },
  clause_ref: { en: "Clause", ar: "البند" },
  cap_amount: { en: "Ceiling amount", ar: "مبلغ الحد الأقصى" },
  expected_penalty: { en: "Expected penalty (computed)", ar: "الغرامة المتوقعة (محسوبة)" },
  vendor_file: { en: "Vendor file", ar: "ملف المورد" },
  cr_number: { en: "CR number", ar: "رقم السجل التجاري" },
  unified_number: { en: "Unified national number", ar: "الرقم الوطني الموحد" },
  vendor_name_ar: { en: "Vendor name", ar: "اسم المنشأة" },
  expiry_date: { en: "Valid until", ar: "صالحة حتى" },
  as_of: { en: "Checked as of", ar: "بتاريخ" },
  superseded: { en: "Older copies (superseded)", ar: "نسخ أقدم (حلّت محلها الأحدث)" },
  dated: { en: "Dated", ar: "بتاريخ الإصدار" },
  // change orders (أوامر التغيير) and the amended contract
  change_orders: { en: "Change orders", ar: "أوامر التغيير" },
  co_no: { en: "Change order no.", ar: "رقم أمر التغيير" },
  co_date: { en: "Change order date", ar: "تاريخ أمر التغيير" },
  direction: { en: "Direction", ar: "الاتجاه" },
  amount_base: { en: "Change value (excl. VAT)", ar: "قيمة التغيير (بدون الضريبة)" },
  amount_with_vat: { en: "Change value (incl. VAT)", ar: "قيمة التغيير (شامل الضريبة)" },
  new_contract_value_with_vat: { en: "Contract value after the change (incl. VAT)", ar: "قيمة العقد بعد التغيير (شامل الضريبة)" },
  new_end_date: { en: "New contract end date", ar: "تاريخ نهاية العقد الجديد" },
  applied: { en: "Applied to this contract", ar: "مطبّق على هذا العقد" },
  change_orders_total: { en: "Change orders total (excl. VAT)", ar: "إجمالي أوامر التغيير (بدون الضريبة)" },
  change_orders_total_with_vat: { en: "Change orders total (incl. VAT)", ar: "إجمالي أوامر التغيير (شامل الضريبة)" },
  amended_contract_value: { en: "Contract value after change orders (base)", ar: "قيمة العقد بعد أوامر التغيير (قبل الضريبة)" },
  amended_contract_value_with_vat: { en: "Contract value after change orders (incl. VAT)", ar: "قيمة العقد بعد أوامر التغيير (شامل الضريبة)" },
  amended_end_date: { en: "Contract end after change orders", ar: "نهاية العقد بعد أوامر التغيير" },
  increases_total: { en: "Increases total", ar: "إجمالي الزيادات" },
  decreases_total: { en: "Decreases total", ar: "إجمالي التخفيضات" },
  increase_limit: { en: "Increase limit (10%)", ar: "حد الزيادة (10٪)" },
  decrease_limit: { en: "Decrease limit (20%)", ar: "حد التخفيض (20٪)" },
  already_included: { en: "Header value already includes the change orders", ar: "قيمة العقد المدخلة تتضمن أوامر التغيير مسبقاً" },
  coc_change_order_value: { en: "COC: change order value (قيمة طلب التغيير)", ar: "المحضر: قيمة طلب التغيير" },
  coc_final_contract_value: { en: "COC: final contract value (قيمة العقد النهائية)", ar: "المحضر: قيمة العقد النهائية" },
  expected_final_contract_value_with_vat: { en: "Expected final contract value (incl. VAT)", ar: "قيمة العقد النهائية المتوقعة (شامل الضريبة)" },
  change_value_basis: { en: "COC change value matched on", ar: "أساس مطابقة قيمة طلب التغيير" },
  // a contract end date no document prints: the term clause + the dated event it runs from
  contract_end_basis: { en: "Contract end date computed from", ar: "تاريخ نهاية العقد محسوب من" },
  term_months: { en: "Term (months)", ar: "المدة (أشهر)" },
  term_days: { en: "Term (days)", ar: "المدة (أيام)" },
  runs_from: { en: "Runs from", ar: "تبدأ من" },
  clause_text: { en: "Clause text", ar: "نص البند" },
  anchor_event: { en: "Dated event", ar: "الواقعة المؤرخة" },
  anchor_date: { en: "Event date", ar: "تاريخ الواقعة" },
  coc_delay_days: { en: "COC: delay days declared", ar: "المحضر: أيام التأخير المصرّح بها" },
  // the contract package (award letter, commencement minutes) vs the contract
  contract: { en: "Contract", ar: "العقد" },
  contract_no: { en: "Contract / tender no.", ar: "رقم العقد / المنافسة" },
  award_letter_no: { en: "Award letter no. cited", ar: "رقم خطاب الترسية المشار إليه" },
  commencement_date: { en: "Works started on", ar: "تاريخ بدء الأعمال" },
  issue_date: { en: "Document date", ar: "تاريخ المستند" },
  reference_no: { en: "Document no.", ar: "رقم المستند" },
  coc_site_handover_date: { en: "COC: site handover / start date", ar: "المحضر: تاريخ تسليم الموقع / بداية الخدمة" },
}

/** Enum-ish evidence values rendered in words — never page text. */
const VALUE_LABELS: Record<string, { en: string; ar: string }> = {
  with_vat: { en: "incl. VAT", ar: "شامل الضريبة" },
  base: { en: "excl. VAT", ar: "بدون الضريبة" },
  increase: { en: "increase", ar: "زيادة" },
  decrease: { en: "decrease", ar: "تخفيض" },
  "month-first": { en: "month/day order", ar: "ترتيب الشهر/اليوم" },
  commencement: { en: "the commencement notice", ar: "إشعار / محضر بدء الأعمال" },
  site_handover: { en: "the site handover", ar: "تسليم الموقع" },
  signing: { en: "contract signing", ar: "توقيع العقد" },
  commencement_date: { en: "commencement date", ar: "تاريخ بدء الأعمال" },
  site_handover_date: { en: "site handover date", ar: "تاريخ تسليم الموقع" },
  signing_date: { en: "signing date", ar: "تاريخ توقيع العقد" },
  not_stated: { en: "not stated in the clause (per the tender conditions)", ar: "غير محددة في البند (وفق كراسة الشروط)" },
}
const ENUM_KEYS = new Set(["per", "kind", "basis", "direction", "applied", "already_included", "date_order", "runs_from", "anchor_event", "rate"])

const HIDDEN_LEAVES = /(^|\.)(bidi_normalized|has_zatca_stamp|status)$/

/** A vendor-file evidence row (engine `_doc_entry`): the values read from
 *  one uploaded document, with the `file` / `page` they were read from and
 *  its doc key. Those three name the row instead of rendering as leaves —
 *  and locate the value in that very file. */
const isDocEntry = (siblings: Record<string, unknown>): boolean => typeof siblings["file"] === "string"
const DOC_ENTRY_META = new Set(["document", "file", "page"])
/** Doc-entry rows that cite a CLAIM document (staged in its own slot at
 *  step 1-3) rather than a vendor-file attachment: the contract's term
 *  clause, the COC's site-handover date. */
const STAGED_DOC_LABELS: Record<string, { en: string; ar: string }> = {
  contract: { en: "Contract", ar: "العقد" },
  contract_boq: { en: "Contract / BoQ", ar: "العقد / جدول الكميات" },
  coc: { en: "Completion certificate (COC)", ar: "محضر الإنجاز" },
  invoice: { en: "Invoice", ar: "الفاتورة" },
  delivery_note: { en: "Delivery note", ar: "إيصال الاستلام" },
}
const STAGED_DOC_TYPES: Record<string, string[]> = {
  contract: ["contract_boq"],
  contract_boq: ["contract_boq"],
  coc: ["coc"],
  invoice: ["invoice"],
  delivery_note: ["delivery_note"],
}
const docEntryKey = (entry: Record<string, unknown>): string =>
  typeof entry["document"] === "string" ? entry["document"] : "other"

/** Where the extractor read a leaf's value: a line-level leaf (a BoQ /
 *  invoice / receipt row identified by its item code) cites the row's page
 *  and file; anything else cites the document header's. page 0 = unknown. */
function locationFor(
  docType: string | null,
  leaf: Leaf,
  extracted?: ClaimDocuments | null
): { page: number; source_file?: string } {
  if (!docType || !extracted) return { page: 0 }
  const item = leaf.siblings["item"] ?? leaf.siblings["item_code"]
  const code = typeof item === "string" || typeof item === "number" ? String(item) : ""
  type Row = { item_code: string; page?: number; source_file?: string }
  type Header = { page?: number; source_file?: string } | null | undefined
  const loc = (rows: Row[] | undefined, header: Header) => {
    const row = code ? rows?.find((r) => r.item_code === code) : undefined
    const src = row ?? header
    return { page: src?.page || 0, source_file: src?.source_file || undefined }
  }
  switch (docType) {
    case "invoice":
      return loc(extracted.invoice?.lines, extracted.invoice)
    case "contract_boq":
      return loc(extracted.boq, extracted.contract)
    case "coc":
      return loc(undefined, extracted.coc)
    case "delivery_note":
      return loc(extracted.receipt?.lines, extracted.receipt)
    case "change_order": {
      // A row names its order (co_no); a top-level amended end date is the
      // order that extends the term; otherwise the first order.
      const orders = extracted.change_orders ?? []
      const no = leaf.siblings["co_no"]
      const key = leaf.path[leaf.path.length - 1] ?? ""
      const order =
        (typeof no === "string" && orders.find((o) => o.co_no === no)) ||
        (key === "amended_end_date" && orders.find((o) => o.new_end_date === leaf.value)) ||
        orders[0]
      return { page: order?.page || 0, source_file: order?.source_file || undefined }
    }
    default:
      return { page: 0 }
  }
}

export function FindingCard({
  finding,
  claim,
  extracted,
}: {
  finding: Finding
  claim?: Claim | null
  /** The run's extracted documents — the penalty-clause leaves use the term's
   *  page + verbatim text as OCR-locate anchors on the scanned contract. */
  extracted?: ClaimDocuments | null
}) {
  const { t, pick, lang } = useLang()
  const { openDocument } = usePdfViewer()

  const leaves = flattenEvidence(finding.evidence).filter(
    (l) =>
      !HIDDEN_LEAVES.test(l.path.join(".")) &&
      !(isDocEntry(l.siblings) && DOC_ENTRY_META.has(l.path[l.path.length - 1] ?? ""))
  )

  /** "Zakat certificate — zakat.pdf (p. 1)"; an unidentified document is
   *  named by its file alone — the reviewer's way to find it. */
  const docEntryLabel = (entry: Record<string, unknown>): string => {
    const file = String(entry["file"] ?? "")
    const page = Number(entry["page"]) || 0
    const where = page ? `${file} (${t("p.", "ص")} ${page})` : file
    const key = docEntryKey(entry)
    if (key === "change_order") {
      // A change-order row is named by its number; the file when unnumbered.
      const no = typeof entry["co_no"] === "string" && entry["co_no"] ? String(entry["co_no"]) : ""
      const name = t(`Change order ${no || "(unnumbered)"}`, `أمر التغيير ${no || "(بدون رقم)"}`)
      return where ? `${name} — ${where}` : name
    }
    if (key === "other") return where
    const staged = STAGED_DOC_LABELS[key]
    if (staged) return `${pick(staged.en, staged.ar)} — ${where}`
    const label = attachmentLabel(key)
    return `${pick(label.en, label.ar)} — ${where}`
  }

  /** Index into the claim's files for a doc-entry row: a change order lives
   *  in the change-order slot, a claim document (contract, COC…) in its
   *  slot, a vendor-file document under its doc key. */
  const docEntryIndex = (entry: Record<string, unknown>): number => {
    const key = docEntryKey(entry)
    const file = String(entry["file"] ?? "") || undefined
    if (key === "change_order") return docIndexFor(claim, file, ["change_order"])
    const slot = STAGED_DOC_TYPES[key]
    if (slot) return docIndexFor(claim, file, slot)
    return attachmentFileIndex(claim!, String(entry["file"]), key)
  }

  /** "lines.0.billed" -> "Lines › #1 › Billed qty" (bilingual); a vendor-file
   *  row names its document in place of the index. */
  const humanPath = (path: string[], siblings?: Record<string, unknown>): string =>
    path
      .map((seg, i) => {
        if (/^\d+$/.test(seg)) return siblings && isDocEntry(siblings) ? docEntryLabel(siblings) : `#${Number(seg) + 1}`
        // "basis" is the penalty clause's "applied to" under contract_penalty,
        // and the VAT basis the COC's change value matched on elsewhere.
        if (seg === "basis" && i === 0) return pick(EVIDENCE_LABELS.change_value_basis.en, EVIDENCE_LABELS.change_value_basis.ar)
        const label = EVIDENCE_LABELS[seg]
        return label ? pick(label.en, label.ar) : seg.replace(/_/g, " ")
      })
      .join(" › ")

  const locate = (leaf: Leaf) => {
    if (!claim) return
    if (isDocEntry(leaf.siblings)) {
      const entry = leaf.siblings
      const index = docEntryIndex(entry)
      if (index === -1) return
      // A term-clause row carries the clause verbatim: it anchors the other
      // leaves of the row ("18" months lands on the clause's 18, not a page
      // number) and is what the OCR-locate finds on a scanned contract.
      const clause = typeof entry["clause_text"] === "string" ? entry["clause_text"] : ""
      openDocument({
        claimId: claim.id,
        index,
        fileName: String(entry["file"]),
        page: Number(entry["page"]) || undefined,
        highlight: String(leaf.value),
        highlightExtra: clause && clause !== String(leaf.value) ? clause : undefined,
        fieldName: `${pick(finding.title_en, finding.title_ar)} — ${humanPath(leaf.path, leaf.siblings)}`,
      })
      return
    }
    const docType = targetDocType(finding.gate, leaf.path)
    const isPenalty = leaf.path.join(".").includes("contract_penalty")
    const penaltyTerm = isPenalty
      ? (extracted?.contract?.penalty_terms ?? []).find(
          (pt) => pt.ref === leaf.siblings["clause_ref"] || pt.rate_percent === leaf.siblings["rate_percent"]
        )
      : undefined
    const where = locationFor(docType, leaf, extracted)
    // Several files may be staged for a doc type — open the one the value was read from.
    const index = docIndexFor(claim, penaltyTerm?.source_file ?? where.source_file, docType ? [docType] : [])
    if (index === -1) return
    const file = claim.source_files[index]
    // The row's item/identifier sibling is marked too, so a unit price lands
    // next to its BoQ line rather than a bare number somewhere on the page.
    const also = ["item", "item_code", "invoice_no", "co_no"]
      .map((k) => leaf.siblings[k])
      .filter((v): v is string | number => typeof v === "string" || typeof v === "number")
      .map(String)
    // Percent leaves highlight the printed form ("10%"); a penalty-clause leaf
    // also carries its page + verbatim clause so the scanned contract's
    // OCR-locate lands straight on the clause.
    const key = leaf.path[leaf.path.length - 1] ?? ""
    const highlight = key.endsWith("_percent") ? `${leaf.value}%` : String(leaf.value)
    const term = penaltyTerm
    openDocument({
      claimId: claim.id,
      index,
      fileName: file.path.split("/").pop(),
      page: term?.page || where.page || undefined,
      highlight,
      highlightAlso: also,
      highlightExtra: term?.text_ar || undefined,
      fieldName: `${pick(finding.title_en, finding.title_ar)} — ${humanPath(leaf.path)}`,
    })
  }

  const canLocate = (leaf: Leaf): boolean => {
    if (!claim || leaf.value === null || typeof leaf.value === "boolean") return false
    if (String(leaf.value).trim() === "") return false
    // Enum-ish fields ("per": day/week, "kind", "direction", "applied") are
    // never page text — except a penalty clause's verbatim "basis".
    const key = leaf.path[leaf.path.length - 1] ?? ""
    if (ENUM_KEYS.has(key) && !(key === "basis" && leaf.path.includes("contract_penalty"))) return false
    if (isDocEntry(leaf.siblings)) return docEntryIndex(leaf.siblings) !== -1
    const docType = targetDocType(finding.gate, leaf.path)
    return docType !== null && claim.source_files.some((f) => f.doc_type === docType)
  }

  const display = (v: Leaf["value"], key = ""): string => {
    if (v === null || v === "") return "—"
    if (typeof v === "boolean") return v ? t("yes", "نعم") : t("no", "لا")
    // a percentage carries its unit — "20" alone reads as an amount
    if (typeof v === "number" && key.endsWith("_percent")) return `${v.toLocaleString("en-US")}${t("%", "٪")}`
    if (typeof v === "number") return Number.isInteger(v) ? v.toLocaleString("en-US") : v.toLocaleString("en-US", { minimumFractionDigits: 2 })
    const word = VALUE_LABELS[String(v)]
    return word ? pick(word.en, word.ar) : String(v)
  }

  return (
    <div className="rounded-lg border border-border bg-card p-3">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-sm font-medium">{pick(finding.title_en, finding.title_ar)}</div>
          <p className="text-muted-foreground mt-1 text-sm">{pick(finding.detail_en, finding.detail_ar)}</p>
        </div>
        <StatusPill status={finding.severity} className="shrink-0" />
      </div>
      <div className="text-muted-foreground mt-2 text-xs">
        {t("Source", "المصدر")}: {lang === "ar" ? localizeDoc(finding.source.doc) : finding.source.doc}
        {finding.source.ref ? ` — ${lang === "ar" ? localizeRef(finding.source.ref) : finding.source.ref}` : ""}
      </div>
      {leaves.length > 0 && (
        <details className="mt-1.5">
          <summary className="text-muted-foreground cursor-pointer select-none text-xs hover:text-foreground">
            {t("Evidence — values compared", "الأدلة — القيم المقارنة")}
          </summary>
          <div className="border-border/70 mt-1.5 overflow-hidden rounded-md border">
            {leaves.map((leaf, i) => (
              <div
                key={i}
                className="border-border/70 bg-muted/40 flex items-center gap-2 border-b px-2.5 py-1.5 text-xs last:border-0"
              >
                <span className="text-muted-foreground min-w-0 flex-1 truncate" dir="auto">
                  {humanPath(leaf.path, leaf.siblings)}
                </span>
                <span className="max-w-[45%] truncate font-medium tabular-nums" dir="auto">
                  {display(leaf.value, leaf.path[leaf.path.length - 1] ?? "")}
                </span>
                {canLocate(leaf) && (
                  <button
                    type="button"
                    onClick={() => locate(leaf)}
                    className="text-primary hover:bg-secondary shrink-0 rounded p-1 transition"
                    aria-label={t("Locate in document", "تحديد الموضع في المستند")}
                    title={t("Locate in document", "تحديد الموضع في المستند")}
                  >
                    <FileSearch className="size-3.5" />
                  </button>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  )
}
