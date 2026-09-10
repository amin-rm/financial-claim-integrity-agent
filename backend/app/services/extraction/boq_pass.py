"""The focused BoQ pass: the bill of quantities read again, on its own pages,
with a table-only prompt — and that read wins when the print confirms it.

Why: the schema-wide read takes five-page chunks, one pass each, and a prompt
that must also lift clauses, dates and header fields. Tables lose rows under
those conditions — the same 76-page contract returned 114 to 133 BoQ rows on
successive runs — and a dropped row is a false "not in the BoQ" finding on
every invoice line it carried. The header digits had the same problem and
the same cure: a small focused read (KEY_FIELDS) that wins over the wide one.

Where the BoQ pages come from (never the model's guess alone):
  * the wide read's own row provenance — every row it returned names its page;
  * the text layer — pages carrying two or more of those rows' prices are the
    same table (a page the wide read skipped, or the BoQ printed a second time
    in the tender booklet); digit-dense neighbours of a BoQ page are its
    continuation. Words are not used: Arabic in a text layer is unreliable.
Measured 2026-09-10 on four client contracts: the invoiced prices located the
BoQ pages exactly from the text layer in all four.

The focused units are one or two pages, so they get the two-pass vote; the
passes are merged row by row (a row one pass dropped is kept, a disagreement
on a number goes to the value the page text prints). Digits are hinted from
the PDF text layer, or from a CU OCR of the page for a scan (half a cent a
page, deterministic across reruns). Decision rule: the focused rows replace
the wide read's rows on those pages when they sum to the printed total, or
when they are at least as many; otherwise the wide read stands. Never fewer
rows than today.
"""

from __future__ import annotations

import base64
import logging
import re
from typing import Any

from app.core.config import get_settings
from app.services.extraction import text_layer

logger = logging.getLogger(__name__)

BOQ_SYSTEM = """\
You are reading the BILL OF QUANTITIES / price schedule (جدول الكميات والأسعار)
pages of a Saudi contract, from page images. Copy what is PRINTED — never
compute, round, or re-guess a digit. If a text hint is attached, it is the
page's own text: copy its digit strings for every value you see in the image.

OUTPUT — return ONLY this JSON (no fences, no commentary):
{"is_boq": true,
 "boq": [{"item_code": "", "description_ar": "", "description_en": "", "unit": "", "unit_price": 0.0, "quantity": 0.0, "amount": 0.0, "page": 0}],
 "printed_total_base": 0.0, "printed_total_with_vat": 0.0}

RULES
- One entry per PRICED ROW, in print order, from EVERY page given. A row is
  priced when it prints a unit price or a quantity. Skip section headers,
  subtotals, "total" rows and recap lines — they are not items.
- item_code is ALWAYS a JSON string exactly as printed ("6.10" stays "6.10",
  "01" stays "01"); Arabic-Indic digits may be copied as printed.
- unit_price and quantity as numbers; amount = the row's printed total when
  the table prints one, else 0.
- printed_total_base / printed_total_with_vat = the table's grand total rows
  when they are printed on these pages (excl. VAT / incl. VAT), else 0.
- page = the 1-based page number WITHIN THE PAGES YOU WERE GIVEN where the
  row is printed (image 1 = page 1).
- is_boq = false when these pages carry no bill of quantities at all.
"""

_MIN_ANCHOR_HITS = 3       # distinct row prices a page must print to count as the same table (two recur in payment schedules)
_DENSE_DIGIT_SHARE = 0.12  # digits / chars: a priced table, not prose
_DENSE_MIN_DIGITS = 40
_TOTAL_TOL = 1.0           # SAR


# ── page selection ───────────────────────────────────────────────────────────


def page_text_layers(path) -> list[str]:
    """The text layer of every page (an empty string for a scanned page), one
    PDFium open for the whole file."""
    from app.services.extraction.pdfium_lock import PDFIUM_LOCK

    if path.suffix.lower() != ".pdf":
        return []
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    out: list[str] = []
    try:
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(str(path))
            try:
                for i in range(len(pdf)):
                    page = pdf[i]
                    try:
                        tp = page.get_textpage()
                        try:
                            out.append(tp.get_text_range() or "")
                        finally:
                            tp.close()
                    finally:
                        page.close()
            finally:
                pdf.close()
    except Exception:
        logger.debug("text layers unavailable for %s", path.name, exc_info=True)
        return []
    return out


def _dense(text: str) -> bool:
    digits = len(re.findall(r"\d", text_layer.normalize(text)))
    return digits >= _DENSE_MIN_DIGITS and digits >= _DENSE_DIGIT_SHARE * max(len(text.strip()), 1)


def select_pages(rows: list[dict[str, Any]], texts: list[str], *, max_pages: int = 24) -> list[int]:
    """The BoQ pages (1-based): the wide read's cited pages, every page whose
    text prints two or more of the rows' distinct prices, and digit-dense
    neighbours of those. `texts` may be empty (a scan): then the cited pages
    alone. Bounded — a BoQ longer than `max_pages` keeps its cited pages
    first."""
    cited = sorted({int(r.get("page") or 0) for r in rows if int(r.get("page") or 0) > 0})
    pages = set(cited)
    if texts:
        n = len(texts)
        prices = {float(r.get("unit_price") or 0) for r in rows if float(r.get("unit_price") or 0) >= 1}
        norms = [text_layer.normalize(t) if len(t.strip()) >= 100 else "" for t in texts]
        if prices:
            for i, norm in enumerate(norms):
                if not norm:
                    continue
                hits = sum(1 for v in prices if text_layer.contains_amount(norm, v))
                if hits >= _MIN_ANCHOR_HITS:
                    pages.add(i + 1)
        # A dense neighbour is the table's continuation — and its own dense
        # neighbour after it: a five-page BoQ is walked from the one page cited.
        work = sorted(pages)
        while work and len(pages) < max_pages:
            p = work.pop(0)
            for q in (p - 1, p + 1):
                if 1 <= q <= n and q not in pages and norms[q - 1] and _dense(texts[q - 1]):
                    pages.add(q)
                    work.append(q)
    ordered = cited + sorted(pages - set(cited))
    return sorted(ordered[:max_pages])


def _units(pages: list[int]) -> list[list[int]]:
    """Consecutive pages in pairs, a lone page on its own: units small enough
    for the two-pass vote and for a full row list in one answer."""
    units: list[list[int]] = []
    for p in pages:
        if units and len(units[-1]) == 1 and units[-1][0] == p - 1:
            units[-1].append(p)
        else:
            units.append([p])
    return units


# ── the focused read ─────────────────────────────────────────────────────────


def _hint_text(path, pages: list[int], texts: list[str]) -> str:
    """The pages' own digits: the text layer when usable, else a CU OCR of
    each page (the scan witness — deterministic, cached with the locate)."""
    joined = "\n".join(texts[p - 1] for p in pages if p - 1 < len(texts))
    if joined and text_layer.usable(joined):
        return joined
    if not get_settings().gpt_vision_scan_witness:
        return ""
    from app.services.extraction.locate import page_text

    parts: list[str] = []
    for p in pages:
        try:
            parts.append(page_text(path, p))
        except Exception:
            logger.warning("boq pass: OCR unavailable for %s p.%d", path.name, p, exc_info=True)
    joined = "\n".join(parts)
    return joined if text_layer.usable(joined) else ""


def _rows_from_raw(raw: dict[str, Any], pages: list[int]) -> tuple[list[dict[str, Any]], float, float, bool]:
    from app.services.extraction.gpt_vision import _coerce_codes, _num, _real_boq_rows

    rows_in = _real_boq_rows(_coerce_codes(raw.get("boq")))
    rows: list[dict[str, Any]] = []
    for r in rows_in:
        try:
            k = int(r.get("page") or 0)
        except (TypeError, ValueError):
            k = 0
        page = pages[k - 1] if 1 <= k <= len(pages) else pages[0]
        rows.append({
            "item_code": str(r.get("item_code") or "").strip(),
            "description_ar": str(r.get("description_ar") or "").strip(),
            "description_en": str(r.get("description_en") or "").strip(),
            "unit": str(r.get("unit") or "").strip(),
            "unit_price": _num(r.get("unit_price")),
            "quantity": _num(r.get("quantity")),
            "amount": _num(r.get("amount")),
            "page": page,
        })
    return rows, _num(raw.get("printed_total_base")), _num(raw.get("printed_total_with_vat")), raw.get("is_boq") is not False


def _key(r: dict[str, Any]) -> str:
    """Row identity across passes: the item code with digit script, case and
    punctuation folded ("6.10" = "٦.١٠" = "6-10"), else the description."""
    code = re.sub(r"[^0-9A-Za-z]+", "", text_layer.normalize(r.get("item_code") or "")).upper()
    return code or text_layer.normalize(r.get("description_ar") or "")[:40]


def merge_passes(a: list[dict[str, Any]], b: list[dict[str, Any]], norm_text: str) -> list[dict[str, Any]]:
    """Two independent reads of the same pages, row by row: a row only one
    pass saw is kept (a dropped row is the failure this pass exists for); a
    row both saw with different numbers takes the pass whose numbers the
    page text prints, else the first pass."""
    by_b = {_key(r): r for r in b}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ra in a:
        k = _key(ra)
        seen.add(k)
        rb = by_b.get(k)
        if rb is None or _same_numbers(ra, rb):
            out.append(ra)
            continue
        wa, wb = _witnessed(ra, norm_text), _witnessed(rb, norm_text)
        out.append(rb if wb > wa else ra)
    out += [rb for k, rb in by_b.items() if k not in seen]
    return out


def _same_numbers(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return abs(float(a.get("unit_price") or 0) - float(b.get("unit_price") or 0)) < 0.005 and abs(float(a.get("quantity") or 0) - float(b.get("quantity") or 0)) < 0.005


def _witnessed(r: dict[str, Any], norm_text: str) -> int:
    if not norm_text:
        return 0
    values = (float(r.get("unit_price") or 0), float(r.get("quantity") or 0), float(r.get("amount") or 0))
    return sum(1 for v in values if v and text_layer.contains_amount(norm_text, v))


def read_boq_pages(path, pages: list[int], texts: list[str], client: Any) -> dict[str, Any] | None:
    """The focused read of the BoQ pages: {rows, printed_total_base,
    printed_total_with_vat, is_boq} with rows on absolute file pages, or None
    when every unit failed."""
    from app.services.extraction.gpt_vision import call_json, render_pages, vision_model

    from concurrent.futures import ThreadPoolExecutor

    s = get_settings()
    units = _units(pages)
    n_passes = max(1, s.gpt_vision_passes)

    def _content(unit: list[int]) -> tuple[list[dict[str, Any]], str]:
        images = [img for p in unit for img in render_pages(path, p - 1, p, dpi=s.gpt_vision_render_dpi)]
        content: list[dict[str, Any]] = [
            {"type": "input_image", "image_url": f"data:{mime};base64,{base64.standard_b64encode(data).decode('ascii')}", "detail": "high"}
            for data, mime in images
        ]
        hint = _hint_text(path, unit, texts)
        if hint:
            content.append({"type": "input_text", "text": text_layer.hint_block(hint)})
        content.append({"type": "input_text", "text": f"File: {path.name} — {len(unit)} page image(s), in order. Return ONLY the JSON object."})
        return content, hint

    # Every (unit, pass) call in flight together — a 19-page scanned BoQ is ten
    # units and twenty calls, one wave rather than a five-minute chain.
    workers = max(1, min(s.gpt_vision_concurrency, len(units) * n_passes))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        prepared = list(pool.map(_content, units))

        def _call(job: tuple[int, int]) -> tuple[int, tuple[list[dict[str, Any]], float, float, bool] | None]:
            ui, _ = job
            content, _ = prepared[ui]
            try:
                raw = call_json(client, system=BOQ_SYSTEM, content=content, model=vision_model(), effort=s.gpt_vision_effort, max_tokens=s.gpt_vision_max_output_tokens)
                return ui, _rows_from_raw(raw, units[ui])
            except Exception:
                logger.exception("boq pass: read failed on %s pages %s", path.name, units[ui])
                return ui, None

        outcomes = list(pool.map(_call, [(ui, k) for ui in range(len(units)) for k in range(n_passes)]))

    rows: list[dict[str, Any]] = []
    total_base = total_vat = 0.0
    any_ok = False
    is_boq = True
    for ui, unit in enumerate(units):
        passes = [res for i, res in outcomes if i == ui and res is not None]
        if not passes:
            continue
        any_ok = True
        hint = prepared[ui][1]
        norm = text_layer.normalize(hint) if hint else ""
        merged = passes[0][0]
        for extra in passes[1:]:
            merged = merge_passes(merged, extra[0], norm)
        rows += merged
        total_base = total_base or max(p[1] for p in passes)
        total_vat = total_vat or max(p[2] for p in passes)
        is_boq = is_boq and any(p[3] for p in passes)
    if not any_ok:
        return None
    return {"rows": rows, "printed_total_base": total_base, "printed_total_with_vat": total_vat, "is_boq": is_boq}


# ── decision ─────────────────────────────────────────────────────────────────


def total_matches(rows: list[dict[str, Any]], printed_base: float, printed_with_vat: float) -> bool:
    """The focused rows sum to a printed grand total (excl. VAT, or incl. VAT
    at the statutory 15 %) — the print confirming the table is complete."""
    if not rows:
        return False
    total = sum((r["amount"] if r.get("amount") else r["unit_price"] * r["quantity"]) for r in rows)
    for printed in (printed_base, printed_with_vat / 1.15 if printed_with_vat else 0.0):
        if printed > 0 and abs(total - printed) <= max(_TOTAL_TOL, printed * 0.001):
            return True
    return False


def refine(path, merged: dict[str, Any], client: Any) -> dict[str, Any]:
    """Apply the focused pass to a merged contract read, in place, and return
    it. Unchanged when there is nothing to locate the BoQ by, when the pages
    carry no BoQ, or when the focused rows are fewer than the wide read's on
    those pages and no printed total confirms them."""
    from app.services.extraction.gpt_vision import dedupe_boq_codes

    docs = merged.get("docs") or {}
    wide: list[dict[str, Any]] = list(docs.get("boq") or [])
    texts = page_text_layers(path)
    pages = select_pages(wide, texts)
    if not pages:
        logger.info("boq pass: no BoQ pages to read on %s", path.name)
        return merged
    result = read_boq_pages(path, pages, texts, client)
    if result is None or not result["is_boq"] or not result["rows"]:
        logger.info("boq pass: %s pages %s — no table read (%s); wide read stands", path.name, pages, "no result" if result is None else "not a BoQ" if not result["is_boq"] else "no rows")
        return merged
    focused = result["rows"]
    on_pages = [r for r in wide if int(r.get("page") or 0) in pages]
    confirmed = total_matches(focused, result["printed_total_base"], result["printed_total_with_vat"])
    if not confirmed and len(focused) < len(on_pages):
        logger.info("boq pass: %s pages %s — focused %d rows < wide %d, no printed total; wide read stands", path.name, pages, len(focused), len(on_pages))
        return merged
    keep = [r for r in wide if int(r.get("page") or 0) not in pages]
    for r in focused:
        r.pop("amount", None)
    docs["boq"] = dedupe_boq_codes([*focused, *keep])
    merged["docs"] = docs
    logger.info(
        "boq pass: %s pages %s — %d rows (wide had %d on those pages, %d elsewhere)%s",
        path.name, pages, len(focused), len(on_pages), len(keep), ", sum confirmed by the printed total" if confirmed else "",
    )
    return merged
