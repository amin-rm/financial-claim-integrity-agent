import { useLang } from "@/lib/i18n"
import { cn, formatMoney } from "@/lib/utils"
import type { ContractDoc, ContractValueRead } from "@/types/domain"

/** Saudi VAT is a statutory 15%. */
const VAT = 1.15

/** What a contract read tells about the value — the document from a step-2
 *  read or a run, or the API's annotation of the latest run. */
export type ContractValueSource = Pick<ContractValueRead, "value_base" | "value_with_vat" | "value_base_derived"> | ContractDoc | null | undefined

export interface ValueBasis {
  /** Which side of VAT the typed figure is on. "with_vat" / "base" when it
   *  matches the contract document (±1 SAR); "assumed" when no document
   *  settles it — the rules then take it as typed, i.e. before VAT. */
  basis: "with_vat" | "base" | "assumed"
  base: number // the pre-VAT figure the ceiling and BoQ matching run on
  withVat: number
  derived: boolean // the base is arithmetic: the contract printed one VAT-inclusive figure
  /** The document's own pair when the typed figure matches neither side. */
  documentBase: number
  documentWithVat: number
}

/** The typed header figure against the contract document. SDB's contracts
 *  print ONE figure, VAT-inclusive (article 4), and D365's header carries the
 *  same figure — so the typed value is usually incl. VAT and the base is
 *  derived; a contract that prints both is matched on either side. */
export function contractValueBasis(typed: number, read: ContractValueSource): ValueBasis {
  const withVat = read?.value_with_vat ?? 0
  const base = read?.value_base ?? 0
  const derived = !!read?.value_base_derived
  if (typed > 0 && withVat > 0 && Math.abs(typed - withVat) <= 1) {
    return { basis: "with_vat", base: base > 0 ? base : round2(typed / VAT), withVat: typed, derived: derived || base <= 0, documentBase: base, documentWithVat: withVat }
  }
  if (typed > 0 && base > 0 && Math.abs(typed - base) <= 1) {
    return { basis: "base", base: typed, withVat: withVat > 0 ? withVat : round2(typed * VAT), derived, documentBase: base, documentWithVat: withVat }
  }
  return { basis: "assumed", base: typed, withVat: round2(typed * VAT), derived: false, documentBase: base, documentWithVat: withVat }
}

function round2(v: number): number {
  return Math.round(v * 100) / 100
}

/** The line under the contract-value input: which side of VAT the typed
 *  figure is, and its counterpart — so the reviewer who sees 12,000,000 in
 *  the contract and 10,434,782.61 on screen knows both are the same value. */
export function ContractValueNote({ typed, read, className }: { typed: number; read: ContractValueSource; className?: string }) {
  const { t } = useLang()
  if (!(typed > 0)) return null
  const b = contractValueBasis(typed, read)
  const cls = cn("text-muted-foreground mt-1 block text-xs tabular-nums", className)
  if (b.basis === "with_vat") {
    return (
      <span className={cls}>
        {t(
          `Includes 15% VAT · before VAT: ${formatMoney(b.base)} — ${b.derived ? "derived from the printed figure ÷ 1.15" : "as printed in the contract"}. The ceiling and the BoQ matching use the before-VAT figure.`,
          `شامل ضريبة القيمة المضافة 15٪ · قبل الضريبة: ${formatMoney(b.base)} — ${b.derived ? "محسوبة من الرقم المطبوع ÷ 1.15" : "كما هي مطبوعة في العقد"}. الحد الأقصى ومطابقة جدول الكميات يعتمدان قيمة ما قبل الضريبة.`
        )}
      </span>
    )
  }
  if (b.basis === "base") {
    return (
      <span className={cls}>
        {t(
          `Before VAT · incl. VAT: ${formatMoney(b.withVat)} — ${b.documentWithVat > 0 ? "as printed in the contract" : "at 15%"}.`,
          `قبل الضريبة · شامل الضريبة: ${formatMoney(b.withVat)} — ${b.documentWithVat > 0 ? "كما هي مطبوعة في العقد" : "بنسبة 15٪"}.`
        )}
      </span>
    )
  }
  if (b.documentBase > 0 || b.documentWithVat > 0) {
    return (
      <span className={cls}>
        {t(
          `Contract document: ${formatMoney(b.documentBase)} before VAT · ${formatMoney(b.documentWithVat)} incl. VAT${b.derived ? " (before-VAT figure derived ÷ 1.15)" : ""}. A figure matching neither is taken as before VAT.`,
          `مستند العقد: ${formatMoney(b.documentBase)} قبل الضريبة · ${formatMoney(b.documentWithVat)} شامل الضريبة${b.derived ? " (قيمة ما قبل الضريبة محسوبة ÷ 1.15)" : ""}. القيمة التي لا تطابق أيًّا منهما تُعامل كقيمة قبل الضريبة.`
        )}
      </span>
    )
  }
  return (
    <span className={cls}>
      {t(`Taken as before VAT · incl. VAT at 15%: ${formatMoney(b.withVat)}.`, `تُعامل كقيمة قبل الضريبة · شامل الضريبة بنسبة 15٪: ${formatMoney(b.withVat)}.`)}
    </span>
  )
}

/** The header figure with its counterpart on one small line beneath — for
 *  the claim header and the claims list. */
export function ContractValuePair({ value, read, className }: { value: number; read: ContractValueSource; className?: string }) {
  const { t } = useLang()
  const b = contractValueBasis(value, read)
  let sub = ""
  if (value > 0 && b.basis === "with_vat") sub = t(`incl. VAT · before VAT ${formatMoney(b.base)}`, `شامل الضريبة · قبل الضريبة ${formatMoney(b.base)}`)
  else if (value > 0 && b.basis === "base") sub = t(`before VAT · incl. VAT ${formatMoney(b.withVat)}`, `قبل الضريبة · شامل الضريبة ${formatMoney(b.withVat)}`)
  else if (value > 0 && read) sub = t(`contract prints ${formatMoney(b.documentWithVat || b.documentBase)}`, `العقد يطبع ${formatMoney(b.documentWithVat || b.documentBase)}`)
  return (
    <span className={cn("inline-block tabular-nums", className)}>
      <span className="block">{formatMoney(value)}</span>
      {sub && <span className="text-muted-foreground block text-xs font-normal">{sub}</span>}
    </span>
  )
}
