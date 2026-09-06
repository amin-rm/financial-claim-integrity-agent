import { FileSearch, GitBranchPlus } from "lucide-react"

import { usePdfViewer } from "@/components/PdfViewerContext"
import { docIndexFor } from "@/lib/evidence"
import { useLang } from "@/lib/i18n"
import { formatMoney } from "@/lib/utils"
import type { ChangeOrderDoc, Claim } from "@/types/domain"

/**
 * The change orders (أوامر التغيير) the agent READ from the uploaded
 * letters, shown at step 2 under the change-order upload — one row per
 * order (number, date, direction, value excl. / incl. VAT, the contract
 * value after the change, a new end date) with a locate button that opens
 * the embedded reader on the order's page and highlights its amount. Read-
 * only: the figures come from the document, never from the form. The
 * locate button appears once the file is staged on the claim (after a run).
 */
export function ChangeOrderCard({ claim, orders }: { claim?: Claim | null; orders: ChangeOrderDoc[] }) {
  const { t, pick } = useLang()
  const { openDocument } = usePdfViewer()

  if (!orders.length) return null

  const directionLabel = (co: ChangeOrderDoc): string =>
    co.direction === "increase"
      ? t("Increase", "زيادة")
      : co.direction === "decrease"
        ? t("Decrease", "تخفيض")
        : co.new_end_date
          ? t("Extension", "تمديد")
          : t("Change", "تغيير")

  const signed = (co: ChangeOrderDoc, v: number): string => (co.direction === "decrease" ? `−${formatMoney(v)}` : `+${formatMoney(v)}`)

  const fileIndex = (co: ChangeOrderDoc): number => docIndexFor(claim, co.source_file, ["change_order"])

  const show = (co: ChangeOrderDoc) => {
    if (!claim) return
    const index = fileIndex(co)
    if (index === -1) return
    const file = claim.source_files[index]
    // Number first: the amount is what the reviewer wants to see on the
    // page; the order number and the new value are marked alongside.
    const amount = co.amount_with_vat || co.amount_base || co.new_contract_value_with_vat || co.new_contract_value_base
    openDocument({
      claimId: claim.id,
      index,
      fileName: file.path.split("/").pop(),
      page: co.page || undefined,
      highlight: amount ? formatMoney(amount) : co.new_end_date || co.co_no,
      highlightAlso: [co.co_no, co.amount_base ? formatMoney(co.amount_base) : "", co.new_end_date].filter((v) => !!v),
      fieldName: t("Change order read from the document", "أمر التغيير كما قُرئ من المستند") + (co.co_no ? ` — ${co.co_no}` : ""),
    })
  }

  return (
    <section className="rounded-xl border border-border bg-card p-4">
      <div className="flex items-center gap-2">
        <GitBranchPlus className="text-primary size-4" />
        <h2 className="text-sm font-semibold">{t("Change orders read from the documents", "أوامر التغيير كما قُرئت من المستندات")}</h2>
      </div>
      <p className="text-muted-foreground mt-0.5 text-xs">
        {t(
          "Each order amends the contract value and end date the gates check against, and the COC must have included its value. Click an order to see it in the document.",
          "كل أمر يعدّل قيمة العقد وتاريخ نهايته اللذين تتحقق منهما البوابات، ويجب أن يكون محضر الإنجاز قد تضمّن قيمته. انقر على الأمر لعرضه في المستند."
        )}
      </p>
      <div className="border-border/70 mt-3 overflow-hidden rounded-md border">
        {orders.map((co, i) => {
          const hasValue = co.amount_base > 0 || co.amount_with_vat > 0
          return (
            <div
              key={`${co.co_no}#${co.source_file ?? ""}#${i}`}
              className="border-border/70 bg-muted/40 flex items-start gap-2 border-b px-2.5 py-2 text-sm last:border-0"
            >
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                  <span className="font-medium" dir="ltr">
                    {co.co_no || t("(unnumbered)", "(بدون رقم)")}
                  </span>
                  {co.co_date && <span className="text-muted-foreground text-xs tabular-nums">{co.co_date}</span>}
                  <span className="bg-secondary text-secondary-foreground rounded px-1.5 py-0.5 text-[11px] font-medium">
                    {directionLabel(co)}
                  </span>
                  {(co.contract_no || co.po_no) && (
                    <span className="text-muted-foreground text-xs" dir="ltr">
                      {[co.contract_no, co.po_no].filter(Boolean).join(" / ")}
                    </span>
                  )}
                </div>
                <div className="text-muted-foreground mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs tabular-nums">
                  {hasValue ? (
                    <>
                      {co.amount_base > 0 && (
                        <span>
                          {t("excl. VAT", "بدون الضريبة")} {signed(co, co.amount_base)}
                        </span>
                      )}
                      {co.amount_with_vat > 0 && (
                        <span>
                          {t("incl. VAT", "شامل الضريبة")} {signed(co, co.amount_with_vat)}
                        </span>
                      )}
                    </>
                  ) : (
                    !co.new_end_date && <span className="text-warn">{t("Value not read — verify the document", "لم تُقرأ القيمة — تُراجع الوثيقة")}</span>
                  )}
                  {(co.new_contract_value_with_vat > 0 || co.new_contract_value_base > 0) && (
                    <span>
                      {t("New contract value", "قيمة العقد الجديدة")}{" "}
                      {co.new_contract_value_with_vat > 0
                        ? `${formatMoney(co.new_contract_value_with_vat)} ${t("incl. VAT", "شامل الضريبة")}`
                        : `${formatMoney(co.new_contract_value_base)} ${t("excl. VAT", "بدون الضريبة")}`}
                    </span>
                  )}
                  {co.new_end_date && (
                    <span>
                      {t("New end date", "تاريخ النهاية الجديد")} {co.new_end_date}
                    </span>
                  )}
                </div>
                {co.subject_ar && (
                  <p dir="rtl" className="text-muted-foreground mt-1 line-clamp-2 text-xs">
                    {co.subject_ar}
                  </p>
                )}
              </div>
              {claim && fileIndex(co) !== -1 && (
                <button
                  type="button"
                  onClick={() => show(co)}
                  className="text-primary hover:bg-secondary shrink-0 rounded p-1 transition"
                  aria-label={pick("Show in document", "عرض في المستند")}
                  title={t("Show in document", "عرض في المستند")}
                >
                  <FileSearch className="size-4" />
                </button>
              )}
            </div>
          )
        })}
      </div>
    </section>
  )
}
