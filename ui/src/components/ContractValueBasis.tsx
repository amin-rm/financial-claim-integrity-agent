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

/** The line under the contract-value input: what the contract says, on both
 *  sides of VAT — so the reviewer who sees 12,000,000 on the page and
 *  10,434,782.61 on screen knows they are the same value. Nothing until a
 *  contract has been read. */
export function ContractValueNote({ typed, read, className }: { typed: number; read: ContractValueSource; className?: string }) {
  const { t } = useLang()
  const withVat = read?.value_with_vat ?? 0
  const base = read?.value_base ?? 0
  if (!(withVat > 0 || base > 0)) return null
  const b = contractValueBasis(typed > 0 ? typed : withVat || base, read)
  const total = withVat > 0 ? withVat : b.withVat
  const before = base > 0 ? base : b.base
  return (
    <span className={cn("text-muted-foreground mt-1 block text-xs tabular-nums", className)}>
      {withVat > 0
        ? t(`Read from the contract: ${formatMoney(total)} including VAT (${formatMoney(before)} before VAT).`, `مقروءة من العقد: ${formatMoney(total)} شامل الضريبة (${formatMoney(before)} قبل الضريبة).`)
        : t(`Read from the contract: ${formatMoney(before)} before VAT (${formatMoney(total)} including VAT).`, `مقروءة من العقد: ${formatMoney(before)} قبل الضريبة (${formatMoney(total)} شامل الضريبة).`)}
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
  else if (value > 0 && read && b.documentWithVat > 0) sub = t(`contract: ${formatMoney(b.documentWithVat)} incl. VAT`, `العقد: ${formatMoney(b.documentWithVat)} شامل الضريبة`)
  else if (value > 0 && read && b.documentBase > 0) sub = t(`contract: ${formatMoney(b.documentBase)} before VAT`, `العقد: ${formatMoney(b.documentBase)} قبل الضريبة`)
  return (
    <span className={cn("inline-block tabular-nums", className)}>
      <span className="block">{formatMoney(value)}</span>
      {sub && <span className="text-muted-foreground block text-xs font-normal">{sub}</span>}
    </span>
  )
}
