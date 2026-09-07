"""Generate the `demo-vendor/change-orders` scenario — change orders
(أوامر التغيير) on the Al-Waha contract (RFQ26/042, 620,000.00 base /
713,000.00 incl. VAT) and the COC variants that do or do not include them.
Fully synthetic, a sibling of generate_demo_scenario.py (whose helpers and
constants it imports; its own fixtures are never touched):

  ChangeOrder-Alwaha-CO-01_increase.pdf     +62,000.00 base (10%), +71,300.00 incl.
                                            VAT -> 682,000.00 / 784,300.00
  ChangeOrder-Alwaha-CO-02_decrease.pdf     −24,800.00 base (4%), −28,520.00 incl.
                                            VAT, after CO-01 -> 657,200.00 / 755,780.00
  ChangeOrder-Alwaha-CO-03_extension.pdf    no value; contract end 2026-11-30 -> 2027-01-31
  ChangeOrder-Alwaha-CO-04_two-in-one.pdf   ONE letter, CO-01 on page 1 and CO-02 on page 2
  ChangeOrder-Alwaha-CO-99_other-contract.pdf  references RFQ26/099 / PO26-00299 (excluded)
  ChangeOrder-Alwaha-CO-01_scan.pdf         CO-01 rasterised — no text layer (the scan path)

  COC-Alwaha_with-change.pdf      قيمة طلب التغيير 71,300.00 / قيمة العقد النهائية 784,300.00
  COC-Alwaha_without-change.pdf   0.00 / 713,000.00 — the client's failure case
  COC-Alwaha_latest-only.pdf      −28,520.00 / 684,480.00 — only CO-02 was logged
  COC-Alwaha_wrong-final.pdf      71,300.00 / 774,300.00 — final value off by 10,000
  COC-Alwaha_change-no-doc.pdf    71,300.00 / 784,300.00 — for the run WITHOUT any
                                  change order uploaded

The claim is the demo-vendor one (invoice INV-2026-0342, 200,000.00 base).
Form values and the expected findings per combination: the README written
next to the PDFs.

Dev tool (segno + pymupdf — AGPL pymupdf never ships in the product).
Run:  .venv/Scripts/python scripts/generate_change_order_scenario.py
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))

from generate_demo_scenario import (  # noqa: E402
    BASE,
    CONTRACT_BASE,
    CONTRACT_NO,
    CONTRACT_TOTAL,
    CONTRACT_VAT,
    DISCLAIMER,
    OUT_ROOT,
    PO_NO,
    TOTAL,
    VAT,
    VENDOR,
    coc_html,
    render,
)

OUT_DIR = OUT_ROOT / "demo-vendor" / "change-orders"

VAT_RATE = 0.15
ORIGINAL_END = "2026-11-30"
NEW_END = "2027-01-31"

# CO-01: +10% of the original value; CO-02: −4%, issued after CO-01. (Not
# −5%: the net of +10% / −5% would equal CO-02's own figure, and a COC
# printing CO-02 alone would look like the sum — a fixture coincidence, not
# a case.)
CO01_BASE = round(CONTRACT_BASE * 0.10, 2)  # 62,000.00
CO01_VAT = round(CO01_BASE * VAT_RATE, 2)  # 9,300.00
CO01_TOTAL = round(CO01_BASE + CO01_VAT, 2)  # 71,300.00
CO01_NEW_BASE = round(CONTRACT_BASE + CO01_BASE, 2)  # 682,000.00
CO01_NEW_TOTAL = round(CONTRACT_TOTAL + CO01_TOTAL, 2)  # 784,300.00

CO02_BASE = round(CONTRACT_BASE * 0.04, 2)  # 24,800.00
CO02_VAT = round(CO02_BASE * VAT_RATE, 2)  # 3,720.00
CO02_TOTAL = round(CO02_BASE + CO02_VAT, 2)  # 28,520.00
CO02_NEW_BASE = round(CO01_NEW_BASE - CO02_BASE, 2)  # 657,200.00
CO02_NEW_TOTAL = round(CO01_NEW_TOTAL - CO02_TOTAL, 2)  # 755,780.00

CO99_BASE = 25_000.00
CO99_VAT = round(CO99_BASE * VAT_RATE, 2)
CO99_TOTAL = round(CO99_BASE + CO99_VAT, 2)

# COC figures (the claim is unchanged: 200,000.00 base)
COC_WITH_CHANGE = (CO01_TOTAL, CO01_NEW_TOTAL)  # 71,300.00 / 784,300.00
COC_WITHOUT_CHANGE = (0.0, CONTRACT_TOTAL)  # 0.00 / 713,000.00
COC_LATEST_ONLY = (-CO02_TOTAL, round(CONTRACT_TOTAL - CO02_TOTAL, 2))  # −28,520.00 / 684,480.00
COC_WRONG_FINAL = (CO01_TOTAL, round(CO01_NEW_TOTAL - 10_000.00, 2))  # 71,300.00 / 774,300.00


def _money(v: float) -> str:
    return f"{v:,.2f}"


def change_order_html(
    *,
    co_no: str,
    co_date: str,
    kind: str,  # "increase" | "decrease" | "extension"
    subject: str,
    reason: str,
    amount_base: float = 0.0,
    old_base: float = CONTRACT_BASE,
    contract_no: str = CONTRACT_NO,
    po_no: str = PO_NO,
    new_end: str = "",
    prior_note: str = "",
    vendor: dict | None = None,
    project: str = "توريد وتركيب أثاث مكتبي للفروع",
    original_end: str = ORIGINAL_END,
) -> str:
    """One approved change order (أمر تغيير) as the bank's procurement
    department issues it: the order number and date, the contract / PO it
    amends, the subject, the change value excl. and incl. VAT, the contract
    value before and after the change, and — for an extension — the new
    completion date."""
    vendor = vendor or VENDOR
    kind_ar = {"increase": "زيادة في قيمة العقد — إضافة أعمال", "decrease": "تخفيض في قيمة العقد — حذف أعمال", "extension": "تمديد مدة العقد — بدون تغيير في القيمة"}[kind]
    kind_en = {"increase": "Increase — additional works", "decrease": "Decrease — omitted works", "extension": "Extension of time — no change in value"}[kind]
    amount_vat = round(amount_base * VAT_RATE, 2)
    amount_total = round(amount_base + amount_vat, 2)
    old_vat = round(old_base * VAT_RATE, 2)
    old_total = round(old_base + old_vat, 2)
    sign = -1.0 if kind == "decrease" else 1.0
    new_base = round(old_base + sign * amount_base, 2)
    new_vat = round(new_base * VAT_RATE, 2)
    new_total = round(new_base + new_vat, 2)
    sign_txt = "−" if kind == "decrease" else "+"
    value_rows = (
        f"""
<h2>قيمة أمر التغيير — Change value</h2>
<table>
<tr><th></th><th>قبل الضريبة</th><th>ضريبة القيمة المضافة (15٪)</th><th>شامل الضريبة</th></tr>
<tr><td><b>قيمة التغيير ({"زيادة" if kind == "increase" else "تخفيض"})</b></td>
    <td><span dir="ltr">{sign_txt}{_money(amount_base)}</span> ر.س</td>
    <td><span dir="ltr">{sign_txt}{_money(amount_vat)}</span> ر.س</td>
    <td><b><span dir="ltr">{sign_txt}{_money(amount_total)}</span> ر.س</b></td></tr>
</table>

<h2>قيمة العقد قبل التعديل وبعده — Contract value before and after</h2>
<table>
<tr><th></th><th>قبل الضريبة</th><th>ضريبة القيمة المضافة (15٪)</th><th>شامل الضريبة</th></tr>
<tr><td>قيمة العقد قبل التعديل</td><td>{_money(old_base)} ر.س</td><td>{_money(old_vat)} ر.س</td><td>{_money(old_total)} ر.س</td></tr>
<tr><td><b>قيمة العقد بعد التعديل (القيمة الجديدة)</b></td><td><b>{_money(new_base)} ر.س</b></td><td><b>{_money(new_vat)} ر.س</b></td><td><b>{_money(new_total)} ر.س</b></td></tr>
</table>
"""
        if kind != "extension"
        else f"""
<h2>مدة العقد — Contract period</h2>
<table>
<tr><th>تاريخ نهاية العقد الحالي</th><th>مدة التمديد</th><th>تاريخ نهاية العقد الجديد</th></tr>
<tr><td><span dir="ltr">{original_end}</span></td><td>62 يوماً</td><td><b><span dir="ltr">{new_end}</span></b></td></tr>
</table>
<p class="clause">لا يترتب على هذا التمديد أي تغيير في قيمة العقد ({_money(old_base)} ر.س قبل الضريبة / {_money(old_total)} ر.س شامل الضريبة)،
ولا يُعد التمديد إقراراً بأي تعويض أو مطالبة إضافية للمورد.</p>
"""
    )
    end_row = (
        f'<tr><td><b>تاريخ نهاية العقد الجديد:</b> <span dir="ltr">{new_end}</span></td><td><b>تاريخ نهاية العقد الأصلي:</b> <span dir="ltr">{original_end}</span></td></tr>'
        if new_end
        else '<tr><td colspan="2"><b>مدة العقد:</b> دون تغيير — حتى <span dir="ltr">' + original_end + "</span></td></tr>"
    )
    return f"""
<body dir="rtl">
<h1>أمر تغيير — Change Order</h1>
<p style="text-align:center">البنك — إدارة المشتريات والعقود</p>
<table class="kv">
<tr><td><b>رقم أمر التغيير:</b> <span dir="ltr">{co_no}</span></td>
    <td><b>تاريخ أمر التغيير:</b> <span dir="ltr">{co_date}</span></td></tr>
<tr><td><b>رقم العقد / التعميد:</b> <span dir="ltr">{contract_no}</span></td>
    <td><b>أمر الشراء:</b> <span dir="ltr">{po_no}</span></td></tr>
<tr><td><b>المورد:</b> {vendor["name_ar"]} — {vendor["name_en"]}</td>
    <td><b>المشروع:</b> {project}</td></tr>
<tr><td colspan="2"><b>نوع التغيير:</b> {kind_ar} — {kind_en}</td></tr>
{end_row}
</table>

<h2>موضوع أمر التغيير — Subject</h2>
<p class="clause"><b>{subject}</b></p>
<p class="clause">{reason}</p>
{prior_note}
{value_rows}

<h2>الاعتماد — Approval</h2>
<p class="clause">تمت الموافقة على أمر التغيير الموضح أعلاه وفق نظام المنافسات والمشتريات الحكومية ولائحته التنفيذية،
ويُعد جزءاً لا يتجزأ من العقد رقم <span dir="ltr">{contract_no}</span>. تُصرف المستخلصات اللاحقة على أساس قيمة العقد
بعد التعديل، ويُدرج أمر التغيير في سجل طلبات التغيير الخاص بالعقد قبل إصدار محضر الإنجاز.</p>
<table class="sig">
<tr><td><b>إدارة المشتريات والعقود</b><br/>الاسم: عبدالرحمن فهد الشمري<br/>التاريخ: <span dir="ltr">{co_date}</span></td>
    <td><b>المورد</b><br/>الاسم: سامي محمد الحربي<br/>التاريخ: <span dir="ltr">{co_date}</span></td></tr>
</table>
{DISCLAIMER}
</body>"""


CO01 = dict(
    co_no="CO-01", co_date="2026-07-01", kind="increase",
    subject="إضافة أعمال: توريد وتركيب أثاث مكتبي إضافي لفرعين جديدين (الدمام والخبر)",
    reason="بناءً على طلب الإدارة المشرفة بضم فرعين جديدين إلى نطاق التوريد، تُضاف الكميات الموضحة في الملحق المرفق "
           "بأسعار الوحدات المعتمدة في جدول الكميات دون تغيير في الأسعار.",
    amount_base=CO01_BASE,
)
CO02 = dict(
    co_no="CO-02", co_date="2026-07-20", kind="decrease",
    subject="حذف أعمال: إلغاء 62 متراً طولياً من بند الفواصل المكتبية الزجاجية (OF-502) لفرع الرياض الرئيسي",
    reason="لعدم الحاجة إلى جزء من الفواصل الزجاجية بعد تعديل المخطط الداخلي للفرع الرئيسي، تُحذف الكمية المذكورة من نطاق التوريد "
           "وتُخفض قيمة العقد بقيمتها.",
    amount_base=CO02_BASE,
    old_base=CO01_NEW_BASE,
    prior_note=f'<p class="clause">ملاحظة: قيمة العقد قبل هذا التعديل هي القيمة بعد أمر التغيير رقم <span dir="ltr">CO-01</span> '
               f"({_money(CO01_NEW_BASE)} ر.س قبل الضريبة).</p>",
)
CO03 = dict(
    co_no="CO-03", co_date="2026-08-01", kind="extension",
    subject="تمديد مدة العقد لمدة 62 يوماً بسبب تأخر جاهزية مواقع الفروع الجديدة",
    reason="نظراً لتأخر أعمال التجهيز المدني في الفرعين المضافين بأمر التغيير رقم CO-01، وهو تأخير لا يُعزى إلى المورد، "
           "تُمدد مدة العقد إلى التاريخ الموضح أدناه.",
    new_end=NEW_END,
)
CO99 = dict(
    co_no="CO-99", co_date="2026-07-05", kind="increase",
    subject="إضافة أعمال: توريد أجهزة عرض تفاعلية لقاعات التدريب",
    reason="بناءً على طلب إدارة التدريب تُضاف الأجهزة الموضحة في الملحق المرفق إلى نطاق عقد التوريد.",
    amount_base=CO99_BASE, old_base=380_000.00, contract_no="RFQ26/099", po_no="PO26-00299",
)


def rasterise(src: Path, dest: Path, *, dpi: int = 150) -> None:
    """A scan of `src`: every page rendered to a JPEG and placed on a fresh
    page — no text layer at all, so the text-layer witness has nothing to
    check and the vision read stands on its own."""
    doc = pymupdf.open(str(src))
    out = pymupdf.open()
    try:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi)
            buf = io.BytesIO(pix.tobytes("jpeg", jpg_quality=85))
            new = out.new_page(width=page.rect.width, height=page.rect.height)
            new.insert_image(new.rect, stream=buf.getvalue())
        out.save(str(dest), garbage=3, deflate=True)
    finally:
        out.close()
        doc.close()
    print(f"wrote {dest.relative_to(OUT_ROOT)} (rasterised, no text layer)")


README = f"""# demo-vendor / change-orders — أوامر التغيير on the Al-Waha contract

Synthetic change orders on the demo-vendor contract (RFQ26/042, PO26-00214:
{CONTRACT_BASE:,.2f} base / {CONTRACT_TOTAL:,.2f} incl. VAT, end {ORIGINAL_END}) and
the COC variants that do or do not include them. Generated by
backend/scripts/generate_change_order_scenario.py; the parent folder's
fixtures are untouched — the claim is the same periodic claim (invoice
`../Invoice-Alwaha-INV-2026-0342_real.pdf`, {BASE:,.2f} base / {TOTAL:,.2f} incl. VAT).

SDB's ask, verbatim: "if a project has an أمر تغيير with a value, add a خانة to
check whether the COC has included the value of the change or not". The
failure they fear: a change order was signed but the COC was created without
it (قيمة طلب التغيير 0.00, قيمة العقد النهائية stale).

## Change orders (step 2, the "Change order (أمر تغيير)" slot)

| File | What it is | Value excl. / incl. VAT | New contract value |
| --- | --- | --- | --- |
| `ChangeOrder-Alwaha-CO-01_increase.pdf` | CO-01, {CO01["co_date"]}: additional works (10%) | +{CO01_BASE:,.2f} / +{CO01_TOTAL:,.2f} | {CO01_NEW_BASE:,.2f} / {CO01_NEW_TOTAL:,.2f} |
| `ChangeOrder-Alwaha-CO-02_decrease.pdf` | CO-02, {CO02["co_date"]}: omitted works (4%), after CO-01 | −{CO02_BASE:,.2f} / −{CO02_TOTAL:,.2f} | {CO02_NEW_BASE:,.2f} / {CO02_NEW_TOTAL:,.2f} |
| `ChangeOrder-Alwaha-CO-03_extension.pdf` | CO-03, {CO03["co_date"]}: extension, no value | — | end {ORIGINAL_END} → {NEW_END} |
| `ChangeOrder-Alwaha-CO-04_two-in-one.pdf` | ONE letter: CO-01 (p.1) and CO-02 (p.2) | as above | as above |
| `ChangeOrder-Alwaha-CO-99_other-contract.pdf` | CO-99 on RFQ26/099 / PO26-00299 — NOT this contract | +{CO99_BASE:,.2f} / +{CO99_TOTAL:,.2f} | excluded |
| `ChangeOrder-Alwaha-CO-01_scan.pdf` | CO-01 rasterised (no text layer) — the scan path | as CO-01 | as CO-01 |

## COC variants (step 3, contract kind WORKS)

All at the claim's {BASE:,.2f} / {VAT:,.2f} / {TOTAL:,.2f}, contract value {CONTRACT_TOTAL:,.2f} incl. VAT,
contract end {ORIGINAL_END}, COC date 2026-06-18.

| File | قيمة طلب التغيير | قيمة العقد النهائية | Meaning |
| --- | --- | --- | --- |
| `COC-Alwaha_with-change.pdf` | {COC_WITH_CHANGE[0]:,.2f} | {COC_WITH_CHANGE[1]:,.2f} | CO-01 included (incl. VAT) |
| `COC-Alwaha_without-change.pdf` | {COC_WITHOUT_CHANGE[0]:,.2f} | {COC_WITHOUT_CHANGE[1]:,.2f} | the client's failure case |
| `COC-Alwaha_latest-only.pdf` | {COC_LATEST_ONLY[0]:,.2f} | {COC_LATEST_ONLY[1]:,.2f} | only CO-02 was logged |
| `COC-Alwaha_wrong-final.pdf` | {COC_WRONG_FINAL[0]:,.2f} | {COC_WRONG_FINAL[1]:,.2f} | change right, final off by 10,000 |
| `COC-Alwaha_change-no-doc.pdf` | {COC_WITH_CHANGE[0]:,.2f} | {COC_WITH_CHANGE[1]:,.2f} | for the run WITHOUT a change order uploaded |

## Form values (the invoice upload prefills the rest)

- Step 1: `../Invoice-Alwaha-INV-2026-0342_real.pdf`; purchase order `{PO_NO}`,
  project / contract no. `{CONTRACT_NO}`; payment no. 1, Periodic; claim date 2026-06-15;
  {BASE:,.0f} / {VAT:,.0f} / {TOTAL:,.0f}.
- Step 2: `../Contract-BoQ-Alwaha-RFQ26-042_real.pdf` in the contract slot;
  contract value `{CONTRACT_BASE:,.0f}` (the ORIGINAL — keep it, the agent amends it);
  contract kind **Works**; contract end date `{ORIGINAL_END}`; prior disbursed 0 / 0 payments;
  the change-order file(s) of the run in the "Change order (أمر تغيير)" slot.
  The card under the slot lists every order read (number, date, direction,
  amounts, new value, new end date) and the field shows "Contract value after
  change orders: …" without overwriting the original.
- Step 3: the COC variant of the run.
- Steps 4–5: no penalties; vendor file from the parent folder (`../CR-…`, `../Zakat-…`,
  `../GOSI-…`, `../AwardLetter-…`, `../WorkCommencement-…`).

## Expected findings per combination

Rules: **A** = `boq.change_order_amends_contract` (gate 2), **B** =
`boq.change_order_within_limits` (gate 2, warn), **C** = `three_way.coc_change_order`
(gate 3 — the client's check). "silent" = not applicable, no row.

| Step 2 change order(s) | Step 3 COC | A | B | C | Also |
| --- | --- | --- | --- | --- | --- |
| none | `COC-Alwaha_without-change.pdf` | silent | silent | silent | everything as the parent scenario (pass) |
| none | `COC-Alwaha_change-no-doc.pdf` | silent | silent | **warn** — the COC reflects a change order that is not in the file, upload it | |
| CO-01 | `COC-Alwaha_with-change.pdf` | pass | pass ({CO01_BASE:,.0f} = the 10% limit) | **pass**, basis incl. VAT | `boq.cumulative_within_contract` evidence shows amended value {CO01_NEW_BASE:,.2f}; `three_way.coc_contract_value` passes on the original {CONTRACT_TOTAL:,.2f} |
| CO-01 | `COC-Alwaha_without-change.pdf` | pass | pass | **FAIL** — "the COC was issued without the change order", names CO-01, expected {CO01_TOTAL:,.2f} / {CO01_NEW_TOTAL:,.2f} | the client's case |
| CO-01 | `COC-Alwaha_wrong-final.pdf` | pass | pass | **FAIL** — change value right, final {COC_WRONG_FINAL[1]:,.2f} should be {CO01_NEW_TOTAL:,.2f} | |
| CO-01 + CO-02 (two files, or CO-04 two-in-one) | `COC-Alwaha_latest-only.pdf` | pass | pass | **warn** — equals CO-02 alone, CO-01 not included | amended value {CO02_NEW_BASE:,.2f} |
| CO-01 + CO-02 | `COC-Alwaha_without-change.pdf` | pass | pass | **FAIL** — neither included | |
| CO-01 + CO-02 | `COC-Alwaha_with-change.pdf` | pass | pass | **FAIL** — {CO01_TOTAL:,.2f} matches neither the sum ({CO01_TOTAL - CO02_TOTAL:,.2f}) nor CO-02; equals CO-01 alone → **warn** naming CO-02 | |
| CO-01 + CO-04 (the same CO-01 twice) | `COC-Alwaha_with-change.pdf` | pass, CO-01 counted once | pass | warn (CO-02 from CO-04 missing on the COC) | |
| CO-03 | `COC-Alwaha_without-change.pdf` | pass, "contract end extended to {NEW_END}" | silent | silent (no value) | `final.delay_from_dates` / `final.coc_contract_end` show `amended_end_date` {NEW_END}; the COC's {ORIGINAL_END} is still accepted |
| CO-99 | any | **FAIL** — references RFQ26/099, excluded | silent | as "none" | the ceiling stays {CONTRACT_BASE:,.2f} |
| CO-01 + CO-99 | `COC-Alwaha_with-change.pdf` | **FAIL** (CO-99), CO-01 applied | pass | pass (compares against CO-01 only) | |
| CO-01_scan | `COC-Alwaha_with-change.pdf` | pass | pass | pass | the scan has no text layer: the vision read + two-pass consensus alone |
| CO-01 with contract value typed as {CO01_NEW_BASE:,.0f} | `COC-Alwaha_with-change.pdf` | pass | **warn** — the header already includes the change orders | pass | the ceiling is not doubled ({CO01_NEW_BASE:,.2f}, not {CO01_NEW_BASE + CO01_BASE:,.2f}) |
| a COC file in the change-order slot | — | — | — | — | the step-2 alert says "doesn't appear to be a change order — reads like a certificate of completion"; nothing applied |

Increase above 10% / decrease above 20% of the original value: not among
these fixtures (CO-01 sits exactly at 10%); rule B warns and still applies
the order — covered by `backend/tests/test_change_orders.py`.

## Client questions this scenario leaves open (see CHANGE-ORDER-REPORT.md)

- Is قيمة طلب التغيير printed incl. or excl. VAT? (Both are accepted; the
  evidence records which one matched.)
- Does قيمة التعميد / العقد on the COC keep the original value or move to
  the amended one after a change order? (Both are accepted.)
- Does the COC's تاريخ نهاية التعميد move with an extension? (Both accepted.)
"""


# ── stretch: the same pair on the HHC fit-out contract (real contract, synthetic satellites)


def hhc() -> None:
    """A change order and a COC pair for the hhc-fitout scenario: +10% of the
    مستخلص ٢ claim value (121,300.00 base / 139,495.00 incl. VAT) on the real
    contract HHC00050 (20,100,000.00 base / 23,115,000.00 incl. VAT), and the
    on-time COC printed with and without it. The parent folder's files are
    not touched; the real contract is never copied here."""
    import generate_hhc_scenario as hhc_gen

    out = hhc_gen.OUT_DIR / "change-orders"
    out.mkdir(parents=True, exist_ok=True)
    co_base = round(hhc_gen.BASE * 0.10, 2)  # 121,300.00
    co_total = round(co_base * (1 + VAT_RATE), 2)  # 139,495.00
    new_total = round(hhc_gen.CONTRACT_TOTAL + co_total, 2)  # 23,254,495.00
    hhc_gen.render(
        out / "ChangeOrder-AlBait-CO-01_increase.pdf",
        change_order_html(
            co_no="CO-HHC-01", co_date="2026-06-20", kind="increase",
            subject="إضافة أعمال: تأهيل الطابق العاشر (منطقة الاستقبال) وفق أسعار جدول الكميات",
            reason="بناءً على طلب الجهة المشرفة بضم منطقة استقبال الطابق العاشر إلى نطاق الأعمال، تُضاف الكميات الموضحة "
                   "في الملحق المرفق بأسعار الوحدات المعتمدة في جدول الكميات والأسعار.",
            amount_base=co_base, old_base=hhc_gen.CONTRACT_BASE, contract_no=hhc_gen.CONTRACT_NO, po_no=hhc_gen.CONTRACT_NO,
            vendor=hhc_gen.VENDOR, project="تأهيل المقر الرئيسي لشركة الصحة القابضة", original_end=hhc_gen.END_DATE,
        ),
    )
    hhc_gen.render(out / "COC-HHC-00518_with-change.pdf", hhc_gen.coc_html(hhc_gen.COC_DATE_ONTIME, late=False, change_value=co_total, final_value=new_total))
    hhc_gen.render(out / "COC-HHC-00518_without-change.pdf", hhc_gen.coc_html(hhc_gen.COC_DATE_ONTIME, late=False, change_value=0.0, final_value=hhc_gen.CONTRACT_TOTAL))
    (out / "README.md").write_text(f"""# hhc-fitout / change-orders — the same check on the real contract

A change order on the REAL 76-page contract HHC00050 ({hhc_gen.CONTRACT_BASE:,.2f} base /
{hhc_gen.CONTRACT_TOTAL:,.2f} incl. VAT, end {hhc_gen.END_DATE}) and the on-time COC printed
with and without it. Generated by backend/scripts/generate_change_order_scenario.py; the
parent folder's files are untouched. Run the parent README's form values (contract value
{hhc_gen.CONTRACT_BASE:,.0f}, Works, payment 2, prior 1 / {hhc_gen.CUMULATIVE_PRIOR:,.0f}), with:

| Step 2 change order | Step 3 COC | Expected |
| --- | --- | --- |
| `ChangeOrder-AlBait-CO-01_increase.pdf` — CO-HHC-01, +{co_base:,.2f} base / +{co_total:,.2f} incl. VAT (10% of the مستخلص ٢ value, 0.6% of the contract) → {hhc_gen.CONTRACT_BASE + co_base:,.2f} / {new_total:,.2f} | `COC-HHC-00518_with-change.pdf` ({co_total:,.2f} / {new_total:,.2f}) | gate 2 passes with the amended value {hhc_gen.CONTRACT_BASE + co_base:,.2f}; gate 3 "COC includes the change order value" **passes** |
| same | `COC-HHC-00518_without-change.pdf` (0.00 / {hhc_gen.CONTRACT_TOTAL:,.2f}) | gate 3 **fails** — the COC was issued without the change order |

The step-4 penalty cap (20% of the contract value, p.37) now measures against the amended
value; the contract's other facts are unchanged.
""", encoding="utf-8")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    render(OUT_DIR / "ChangeOrder-Alwaha-CO-01_increase.pdf", change_order_html(**CO01))
    render(OUT_DIR / "ChangeOrder-Alwaha-CO-02_decrease.pdf", change_order_html(**CO02))
    render(OUT_DIR / "ChangeOrder-Alwaha-CO-03_extension.pdf", change_order_html(**CO03))
    render(OUT_DIR / "ChangeOrder-Alwaha-CO-04_two-in-one.pdf", [change_order_html(**CO01), change_order_html(**CO02)])
    render(OUT_DIR / "ChangeOrder-Alwaha-CO-99_other-contract.pdf", change_order_html(**CO99))
    rasterise(OUT_DIR / "ChangeOrder-Alwaha-CO-01_increase.pdf", OUT_DIR / "ChangeOrder-Alwaha-CO-01_scan.pdf")
    for name, (change, final) in (
        ("COC-Alwaha_with-change.pdf", COC_WITH_CHANGE),
        ("COC-Alwaha_without-change.pdf", COC_WITHOUT_CHANGE),
        ("COC-Alwaha_latest-only.pdf", COC_LATEST_ONLY),
        ("COC-Alwaha_wrong-final.pdf", COC_WRONG_FINAL),
        ("COC-Alwaha_change-no-doc.pdf", COC_WITH_CHANGE),
    ):
        render(OUT_DIR / name, coc_html(BASE, VAT, TOTAL, change_value=change, final_value=final))
    (OUT_DIR / "README.md").write_text(README, encoding="utf-8")
    print(f"README + {len(list(OUT_DIR.glob('*.pdf')))} PDFs in {OUT_DIR.relative_to(OUT_ROOT.parent)}")
    print(f"(contract VAT {CONTRACT_VAT:,.2f} unchanged; the parent folder's fixtures were not touched)")
    hhc()


if __name__ == "__main__":
    main()
