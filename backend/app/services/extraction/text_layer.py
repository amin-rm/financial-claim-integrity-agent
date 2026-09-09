"""The PDF text layer as a second witness for the GPT vision read.

Born-digital invoices (the majority of what vendors submit) carry their
digits EXACTLY in the text layer — no perception step, so no transposed or
miscounted digits. The same text layer is unreliable about everything else:
Arabic comes out reversed or as mojibake from custom font CMaps, table cells
land out of order, currency glyphs map to random code points ("元" for ر.س).
The vision model has the opposite profile: it knows WHICH value is the total
and which the VAT, but on a long digit string it transposes ("301…" for
"310…") or loses count of repeated zeros.

So the two are paired with a fixed division of labour: the image decides what
a value IS; the text layer decides its exact digits. Two uses:

  • a HINT: when the text layer is usable it is appended to the focused
    key-field verify call, so the model can copy digit strings from text it
    sees confirmed in the image (never from garbled text alone);
  • a deterministic CHECK, in code, after the reads are settled: every
    identifier and amount the model produced is looked for in the normalised
    text. Found → confident. Not found, but a unique near-variant (one
    transposition / one digit / a zero-run of a different length) is → that
    variant replaces the read, for identifiers outright, for amounts only if
    the invoice arithmetic (lines = net, net + VAT = total) holds afterwards
    and did not before. Nothing is reported to the reviewer — this is the
    reader getting the digits right, not a finding.

Scanned pages have no text layer (or an OCR layer we do not trust: it fails
the digit-run gate or simply matches nothing) and take today's image-only
path unchanged.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from app.services.extraction.pdfium_lock import PDFIUM_LOCK
from app.services.extraction.textnorm import AR_DIGITS, fold_digits, strip_invisible

logger = logging.getLogger(__name__)

_AR_DIGITS = AR_DIGITS
_DIGIT_RUN = re.compile(r"\d+")
_NUM_TOKEN = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])")
# Comma / thin- or narrow-nbsp / Arabic thousands separator (never a plain
# space: "200.00 330.00" are two cells): between a digit and EXACTLY three
# digits not followed by a fourth ("63,333.33" → "63333.33"; a decimal comma
# "2,50" stays). Mirrors the viewer's normalisation.
_THOUSANDS = re.compile(r"(?<=\d)[,٬  ](?=\d{3}(?!\d))")

_IDENTIFIER_FIELDS = {
    "invoice": ("invoice_no", "seller_vat_number"),
    "coc": ("coc_no", "invoice_ref", "contract_no", "award_letter_no"),
    "receipt": ("receipt_no",),
    "contract": ("contract_no",),
    "change_orders": ("co_no", "contract_no", "po_no"),  # a LIST section: every order is witnessed
}
_MIN_ID_LEN = 5  # shorter identifiers are too easy to "find" by accident
_LONG_ID_LEN = 10  # a 10-digit CR or 15-digit VAT number: long enough that two wrong digits still name one printed run
_AMOUNT_TOL = 1.0  # SAR; rounding on printed totals
_VAT_RATE = 0.15


# ── extraction ───────────────────────────────────────────────────────────────


def pages_text(path: Path, start: int, end: int) -> str:
    """Text of pages [start, end) (0-based) joined by form feeds; "" when the
    file is not a PDF, is unreadable, or the pages carry no text layer."""
    if path.suffix.lower() != ".pdf":
        return ""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return ""
    chunks: list[str] = []
    try:
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(str(path))
            try:
                for i in range(start, min(end, len(pdf))):
                    page = pdf[i]
                    try:
                        tp = page.get_textpage()
                        try:
                            chunks.append(tp.get_text_range() or "")
                        finally:
                            tp.close()
                    finally:
                        page.close()
            finally:
                pdf.close()
    except Exception:
        logger.debug("text layer unavailable for %s", path.name, exc_info=True)
        return ""
    return "\f".join(chunks)


def unit_text(unit: Any) -> str:
    """The text layer of one reader unit (a page range of a PDF)."""
    return pages_text(unit.path, unit.page_offset, unit.page_offset + unit.page_count)


# ── normalisation ────────────────────────────────────────────────────────────


def _is_arabic_mark(c: str) -> bool:
    cp = ord(c)
    return cp == 0x0640 or 0x064B <= cp <= 0x0652 or cp == 0x0670


def normalize(s: str) -> str:
    """Matching form: Arabic-Indic digits → ASCII, Arabic decimal separator →
    ".", invisible format characters (bidi marks, zero-width joiners) dropped,
    presentation forms folded (NFKC), tatweel/harakat dropped, thousands
    separators dropped, lower-cased, whitespace collapsed. Digits and their
    order are the only thing that survives intact — which is the point. The
    folds are the shared ones of extraction/textnorm.py, so what this
    witness confirms the OCR locate and the viewer can find too."""
    s = strip_invisible(fold_digits(s))
    s = unicodedata.normalize("NFKC", s)
    s = "".join(c for c in s if not _is_arabic_mark(c))
    s = _THOUSANDS.sub("", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def usable(text: str) -> bool:
    """Whether the text layer is worth showing the model as a hint: it has
    the digit runs a document header carries (an identifier or an amount is
    4+ digits) and is not mostly replacement / control garbage. Garbled
    Arabic is fine — the digits are what the hint is for."""
    if not text:
        return False
    runs = [r for r in _DIGIT_RUN.findall(text.translate(_AR_DIGITS)) if len(r) >= 4]
    if len(runs) < 3:
        return False
    junk = sum(1 for c in text if c == "�" or (ord(c) < 32 and c not in "\n\r\t\f"))
    return junk <= len(text) * 0.05


def hint_block(text: str, *, max_chars: int = 12000) -> str:
    """The prompt fragment carrying the text layer to the verify read."""
    body = text if len(text) <= max_chars else text[:max_chars] + "\n…[truncated]"
    return (
        "TEXT LAYER of the same page(s), extracted directly from the PDF (not OCR). "
        "Its digits are exact, but its words may be reversed, garbled or out of order — "
        "ignore it wherever it is unreadable, and never take a value from it that you cannot "
        "see in the image. For an identifier or an amount you DO see in the image, copy the "
        "digit string from here rather than transcribing it from the pixels.\n"
        "<<<\n" + body + "\n>>>"
    )


# ── matching ─────────────────────────────────────────────────────────────────


def amount_forms(v: float) -> list[str]:
    """Printed renderings of a number, normalised: "230000.00", "230000",
    "2.5" — thousands separators are already gone from the text."""
    out = [f"{v:.2f}"]
    if float(v).is_integer():
        out.append(str(int(v)))
    else:
        g = f"{v:g}"
        if g not in out:
            out.append(g)
    return out


def _bounded(text: str, needle: str) -> bool:
    """`needle` occurs in `text` not glued to more digits on either side (so
    "230000" is not found inside "1230000"; "230000" IS found in "230000.00")."""
    i = text.find(needle)
    while i != -1:
        before = text[i - 1] if i > 0 else ""
        after = text[i + len(needle)] if i + len(needle) < len(text) else ""
        if not before.isdigit() and not after.isdigit():
            return True
        i = text.find(needle, i + 1)
    return False


def contains_amount(norm_text: str, v: float) -> bool:
    return any(_bounded(norm_text, f) for f in amount_forms(v))


_MINUS = ("-", "−", "–")


def printed_negative(norm_text: str, v: float) -> bool:
    """Whether the figure occurs in the text ONLY with a minus attached —
    in front of it ("-35650.00"), or behind it with the spacing an RTL
    layout leaves ("35650.00 - :") — never bare. False when it is absent
    or printed positive anywhere."""
    seen = negative = 0
    for form in amount_forms(abs(v)):
        i = norm_text.find(form)
        while i != -1:
            before = norm_text[i - 1] if i > 0 else ""
            end = i + len(form)
            after = norm_text[end] if end < len(norm_text) else ""
            if not before.isdigit() and not after.isdigit() and after != ".":
                seen += 1
                trailing = norm_text[end:end + 3].lstrip(" ")
                if before in _MINUS or (trailing[:1] in _MINUS and not trailing[1:2].isdigit()):
                    negative += 1
            i = norm_text.find(form, i + 1)
    return seen > 0 and negative == seen


def contains_identifier(norm_text: str, ident: str) -> bool:
    """The identifier as printed ("inv-2026-0342"), or — spacing and
    punctuation aside — its digit runs in sequence in the text's digit runs."""
    n = normalize(ident)
    if not n:
        return False
    if _bounded(norm_text, n):
        return True
    runs = _DIGIT_RUN.findall(n)
    if not runs:
        return False
    text_runs = _DIGIT_RUN.findall(norm_text)
    k = len(runs)
    return any(text_runs[i : i + k] == runs for i in range(len(text_runs) - k + 1))


def _collapse_zero_runs(s: str) -> str:
    return re.sub(r"0+", "0", s)


def near(a: str, b: str) -> bool:
    """One vision slip apart: an adjacent transposition, one substituted /
    inserted / dropped character, or zero-runs of different lengths
    ("100000" vs "1000000"). Identical strings are NOT near — that is a
    match, handled before this is asked."""
    if a == b or not a or not b:
        return False
    la, lb = len(a), len(b)
    if la == lb:
        diff = [i for i in range(la) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        if len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]:
            return True
    elif abs(la - lb) == 1:
        s, t = (a, b) if la < lb else (b, a)
        i = 0
        while i < len(s) and s[i] == t[i]:
            i += 1
        if s[i:] == t[i + 1 :]:
            return True
    if abs(la - lb) <= 2 and _collapse_zero_runs(a) == _collapse_zero_runs(b):
        return True
    return False


def _unique(cands: set[str]) -> str | None:
    return next(iter(cands)) if len(cands) == 1 else None


def _within_two_digits(a: str, b: str) -> bool:
    """Same length, one or two positions differ — the net for a long
    identifier the reader got two digits wrong in (٨٥١ read as ١٨١ in the
    middle of a 15-digit VAT number; ٢ and ٣ read as ٧ in a 10-digit CR —
    both on crisp born-digital certificates)."""
    if len(a) != len(b) or a == b:
        return False
    return sum(1 for x, y in zip(a, b) if x != y) <= 2


def near_identifier(norm_text: str, ident: str) -> str | None:
    """The ONE token in the text a single slip away from `ident` — in its
    printed form, or in digits-only form for a purely numeric identifier.
    A long numeric identifier (a VAT number) that nothing is one slip from
    is also allowed a printed run two digits away, still only if it is the
    only one. None when nothing or more than one thing is near (ambiguous =
    leave it)."""
    n = normalize(ident)
    if len(n) < _MIN_ID_LEN:
        return None
    tokens = set(re.split(r"[\s:;,()\[\]<>\"']+", norm_text))
    hits = {t for t in tokens if len(t) >= _MIN_ID_LEN and near(t, n)}
    if hits:
        return _unique(hits)
    if n.isdigit():
        runs = [r for r in _DIGIT_RUN.findall(norm_text) if len(r) >= _MIN_ID_LEN]
        one = {r for r in runs if near(r, n)}
        if one:
            return _unique(one)
        if len(n) >= _LONG_ID_LEN:
            return _unique({r for r in runs if _within_two_digits(r, n)})
    return None


def near_amounts(norm_text: str, v: float) -> list[float]:
    """Every distinct number printed in the text a single slip away from `v`
    (in any of its printed forms). Several are common — "200000" and
    "230000" are both one slip from a miscounted "2300000" — so the caller
    disambiguates with the invoice arithmetic, never by picking one."""
    forms = amount_forms(v)
    hits: set[float] = set()
    for tok in _NUM_TOKEN.findall(norm_text):
        f = _safe_float(tok)
        if f is None or f == v:
            continue
        if any(near(c, form) for c in amount_forms(f) for form in forms):
            hits.add(f)
    return sorted(hits)


def _safe_float(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        return None


# ── invoice arithmetic ───────────────────────────────────────────────────────


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _close(a: float, b: float, tol: float = _AMOUNT_TOL) -> bool:
    return abs(a - b) <= tol


def invoice_consistent(inv: dict[str, Any]) -> bool | None:
    """True/False when the header can be checked (lines sum to the net, or
    the VAT is 15% of the net); None when nothing in it can be checked."""
    total, vat = _f(inv.get("total_with_vat")), _f(inv.get("vat_amount"))
    lines = [ln for ln in (inv.get("lines") or []) if isinstance(ln, dict)]
    net = total - vat
    checks: list[bool] = []
    if lines and any(_f(ln.get("amount")) for ln in lines):
        checks.append(_close(sum(_f(ln.get("amount")) for ln in lines), net))
    if vat > 0 and net > 0:
        checks.append(_close(vat, net * _VAT_RATE, max(_AMOUNT_TOL, net * 0.001)))
    if not checks:
        return None
    return all(checks)


def _coc_claim_checks(coc: dict[str, Any]) -> list[bool]:
    net, vat, total = _f(coc.get("claim_net")), _f(coc.get("vat_amount")), _f(coc.get("claim_amount"))
    checks: list[bool] = []
    if net > 0 and vat > 0 and total > 0:
        checks.append(_close(net + vat, total))
    if net > 0 and vat > 0:
        checks.append(_close(vat, net * _VAT_RATE, max(_AMOUNT_TOL, net * 0.001)))
    return checks


def _coc_change_checks(coc: dict[str, Any]) -> list[bool]:
    contract, change, final = _f(coc.get("contract_value_with_vat")), _f(coc.get("change_order_value")), _f(coc.get("final_contract_value_with_vat"))
    if contract > 0 and final > 0 and change != 0:
        # The printed change value may be signed or absolute, incl. or excl.
        # VAT (a client question): any of those readings adding up counts.
        return [any(_close(contract + c, final) for c in (change, -change, change * (1 + _VAT_RATE), -change * (1 + _VAT_RATE)))]
    return []


def _verdict(checks: list[bool]) -> bool | None:
    return all(checks) if checks else None


def coc_claim_consistent(coc: dict[str, Any]) -> bool | None:
    """The COC restates the claim as net + VAT = total (and VAT = 15% of
    net); True/False when at least one of those can be checked, None when
    the print carries only the total."""
    return _verdict(_coc_claim_checks(coc))


def coc_change_consistent(coc: dict[str, Any]) -> bool | None:
    """The COC's change-order fields: contract value + change value = final
    value; None when the print carries no change value."""
    return _verdict(_coc_change_checks(coc))


def coc_consistent(coc: dict[str, Any]) -> bool | None:
    """Both COC arithmetic groups at once (the claim restatement and the
    change-order fields); None when neither can be checked."""
    return _verdict(_coc_claim_checks(coc) + _coc_change_checks(coc))


def change_order_consistent(co: dict[str, Any]) -> bool | None:
    """A change order prints its value excl. and incl. VAT (15% apart), the
    contract value after the change the same way, and — when both pairs are
    printed — the same original value is implied on both sides (new − change,
    excl. and incl. VAT, 15% apart). True/False when at least one of those
    can be checked, None when the print carries too little."""
    base, total = _f(co.get("amount_base")), _f(co.get("amount_with_vat"))
    new_base, new_total = _f(co.get("new_contract_value_base")), _f(co.get("new_contract_value_with_vat"))
    checks: list[bool] = []
    if base > 0 and total > 0:
        checks.append(_close(total, base * (1 + _VAT_RATE), max(_AMOUNT_TOL, base * 0.001)))
    if new_base > 0 and new_total > 0:
        checks.append(_close(new_total, new_base * (1 + _VAT_RATE), max(_AMOUNT_TOL, new_base * 0.001)))
    if base > 0 and total > 0 and new_base > 0 and new_total > 0:
        sign = -1.0 if co.get("direction") == "decrease" else 1.0
        old_base, old_total = new_base - sign * base, new_total - sign * total
        checks.append(_close(old_total, old_base * (1 + _VAT_RATE), max(_AMOUNT_TOL, abs(old_base) * 0.001)))
    if not checks:
        return None
    return all(checks)


def line_consistent(ln: dict[str, Any]) -> bool:
    q, u, a = _f(ln.get("quantity")), _f(ln.get("unit_price")), _f(ln.get("amount"))
    return a > 0 and _close(q * u, a, max(_AMOUNT_TOL, a * 0.001))


# ── reconcile ────────────────────────────────────────────────────────────────


def reconcile(docs: dict[str, Any], text: str) -> list[str]:
    """Settle the model's digit strings against the page text, in place.
    Returns a log of the corrections made (empty = every value checked was
    found in the text, or nothing could be settled)."""
    norm = normalize(text)
    if len(_DIGIT_RUN.findall(norm)) < 3:
        return []  # no text layer to speak of — a scan; nothing to check against
    changed: list[str] = []

    for section, fields in _IDENTIFIER_FIELDS.items():
        block = docs.get(section)
        items = block if isinstance(block, list) else [block]  # a list section: every item is witnessed
        for i, doc in enumerate(items):
            if not isinstance(doc, dict):
                continue
            label = f"{section}[{i}]" if isinstance(block, list) else section
            for f in fields:
                cur = doc.get(f)
                if not isinstance(cur, str) or len(normalize(cur)) < _MIN_ID_LEN or contains_identifier(norm, cur):
                    continue
                alt = near_identifier(norm, cur)
                if alt and alt != normalize(cur):
                    doc[f] = _restyle(cur, alt)
                    changed.append(f"{label}.{f}: {cur!r} -> {doc[f]!r}")

    inv = docs.get("invoice")
    if isinstance(inv, dict):
        changed += _reconcile_invoice(inv, norm)
    coc = docs.get("coc")
    if isinstance(coc, dict):
        changed += _reconcile_coc(coc, norm)
    con = docs.get("contract")
    if isinstance(con, dict):
        changed += _reconcile_contract(con, norm)
    for i, co in enumerate(docs.get("change_orders") or []):
        if isinstance(co, dict):
            changed += _reconcile_change_order(co, norm, i)
    return changed


def _reconcile_change_order(co: dict[str, Any], norm: str, index: int) -> list[str]:
    """Same gate as the COC header: only a change order whose printed
    excl / incl-VAT pairs do not agree as read, and only the single
    near-variant that makes them agree."""
    changed: list[str] = []
    if change_order_consistent(co) is not False:
        return changed
    for k in ("amount_with_vat", "amount_base", "new_contract_value_with_vat", "new_contract_value_base"):
        cur = _f(co.get(k))
        if cur <= 0 or contains_amount(norm, cur):
            continue
        repairs = [alt for alt in near_amounts(norm, cur) if change_order_consistent({**co, k: alt}) is True]
        if len(repairs) == 1:
            changed.append(f"change_orders[{index}].{k}: {cur!r} -> {repairs[0]!r}")
            co[k] = repairs[0]
            break
    return changed


def _reconcile_contract(con: dict[str, Any], norm: str) -> list[str]:
    """The contract prints its value once or twice (excl / incl VAT). A value
    the text does NOT print, with a unique near-variant that IS printed and
    keeps the pair VAT-consistent (equal to the other value, or exactly 15%
    apart), takes the variant — the slip that read (14,950,000) as 4,950,000
    on a page that prints the figure verbatim. A pair left EQUAL by the
    repair is the one printed figure read into both fields; the excl-VAT
    side is then derived (statutory 15%), mirroring the read-time rule."""
    changed: list[str] = []
    changed += _settle_value_basis(con, norm)
    for k, other_k in (("value_with_vat", "value_base"), ("value_base", "value_with_vat")):
        cur = _f(con.get(k))
        if cur <= 0 or contains_amount(norm, cur):
            continue
        if k == "value_base" and con.get("value_base_derived"):
            continue  # arithmetic, not a printed figure — nothing to witness
        other = _f(con.get(other_k))

        def _fits(v: float) -> bool:
            if other <= 0:
                return True  # no second value to corroborate — the printed near-variant is the evidence
            tol = max(_AMOUNT_TOL, other * 0.001)
            return _close(v, other, tol) or _close(v, other * (1 + _VAT_RATE), tol) or _close(other, v * (1 + _VAT_RATE), tol)

        repairs = [alt for alt in near_amounts(norm, cur) if _fits(alt)]
        if len(repairs) == 1:
            changed.append(f"contract.{k}: {cur!r} -> {repairs[0]!r}")
            con[k] = repairs[0]
    base, total = _f(con.get("value_base")), _f(con.get("value_with_vat"))
    if changed and total > 0 and base > 0 and abs(base - total) < 1.0:
        con["value_base"] = round(total / (1 + _VAT_RATE), 2)
        changed.append(f"contract.value_base: {base!r} -> {con['value_base']!r} (one printed figure, VAT-inclusive)")
    return changed


# ── COC dates: the D365 completion certificate prints month-first ────────────
# Read on the client's own prints (four distinct محضر الإنجاز, 2026-09-08):
# every SLASH date the report generates (التاريخ, تاريخ التعميد, تاريخ نهاية
# التعميد, تاريخ محضر تسليم الموقع) is MM/DD/YYYY — 08/18/2026, 12/17/2025,
# 07/13/2028, 01/20/2026 — while the signature block's DASH dates are
# DD-MM-YYYY (18-08-2026) and restate the header date. The reader copies the
# strings as printed; this settles the order in code: an unambiguous printed
# date (a part above 12) decides for the whole print, else the dash/slash
# pair does, else the report's known convention. One print, one convention.
COC_DATE_FIELDS = ("coc_date", "contract_start_date", "contract_end_date", "site_handover_date")
_NUM_DATE = re.compile(r"(?<![\d/\-.])(\d{1,4})([/\-.])(\d{1,2})\2(\d{1,4})(?![\d/\-.])")
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def _fold(s: str) -> str:
    """ASCII digits, bidi / zero-width marks dropped — what a date match needs."""
    return _INVISIBLE.sub("", (s or "").translate(_AR_DIGITS))


class PrintedDate:
    __slots__ = ("a", "b", "y", "sep", "iso")

    def __init__(self, a: int, b: int, y: int, sep: str, iso: bool):
        self.a, self.b, self.y, self.sep, self.iso = a, b, y, sep, iso


def printed_dates(text: str) -> list[PrintedDate]:
    """Every numeric date the text prints: (first part, second part, year,
    separator); an ISO print is flagged and carries (month, day)."""
    out: list[PrintedDate] = []
    for m in _NUM_DATE.finditer(_fold(text)):
        p1, sep, p2, p3 = m.group(1), m.group(2), m.group(3), m.group(4)
        if len(p1) == 4 and len(p3) <= 2:
            out.append(PrintedDate(int(p2), int(p3), int(p1), sep, True))
        elif len(p3) == 4 and len(p1) <= 2:
            out.append(PrintedDate(int(p1), int(p2), int(p3), sep, False))
    return out


def slash_convention(dates: list[PrintedDate]) -> str | None:
    """"mdy" / "dmy" for the slash dates of one print, None when the print
    does not say: an unambiguous slash date decides; else a dash date (the
    day-first signature block) that restates a slash date decides."""
    slash = [d for d in dates if d.sep == "/" and not d.iso]
    votes: set[str] = set()
    for d in slash:
        if d.a > 12 >= d.b:
            votes.add("dmy")
        elif d.b > 12 >= d.a:
            votes.add("mdy")
    if votes:
        return votes.pop() if len(votes) == 1 else None
    dash = [d for d in dates if d.sep != "/" and not d.iso and d.a != d.b]
    for s in slash:
        for h in dash:
            if h.y != s.y:
                continue
            if (s.a, s.b) == (h.b, h.a):
                votes.add("mdy")
            elif (s.a, s.b) == (h.a, h.b):
                votes.add("dmy")
    return votes.pop() if len(votes) == 1 else None


def _iso(y: int, mo: int, d: int) -> str | None:
    """ISO of a Gregorian calendar date; None for an impossible one or a
    Hijri year (1447/01/01 is not the year 1447 AD — left as printed)."""
    if not 1900 <= y <= 2200:
        return None
    try:
        import datetime as _dt

        return _dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def resolve_coc_date(value: str, printed: list[PrintedDate], convention: str | None, *, default_slash: str = "mdy") -> str | None:
    """ISO for one COC date the reader returned — as printed ("07/06/2026",
    "06-07-2026") or already reordered by the model ("2026-06-07"). A slash
    string follows the print's convention (its own unambiguous parts first);
    a dash / dot string is day-first unless impossible; a model-derived ISO
    date is re-ordered only when the page prints that day/month pair as a
    slash date and the convention says the other order. None = not a date."""
    s = _fold(value).strip()
    m = _NUM_DATE.fullmatch(s)
    if not m:
        return None
    p1, sep, p2, p3 = m.group(1), m.group(2), m.group(3), m.group(4)
    if len(p1) == 4:
        y, mo, d = int(p1), int(p2), int(p3)
        pair = [p for p in printed if p.sep == "/" and not p.iso and p.y == y and {p.a, p.b} == {mo, d}]
        if not pair or mo == d:
            return _iso(y, mo, d)
        p = pair[0]
        mo, d = (p.a, p.b) if (convention or default_slash) == "mdy" else (p.b, p.a)
        return _iso(y, mo, d)
    if len(p3) != 4:
        return None
    a, b, y = int(p1), int(p2), int(p3)
    if sep == "/":
        c = "dmy" if a > 12 >= b else "mdy" if b > 12 >= a else (convention or default_slash)
        mo, d = (a, b) if c == "mdy" else (b, a)
    else:
        d, mo = (b, a) if a <= 12 < b else (a, b)
    return _iso(y, mo, d)


def settle_coc_dates(coc: Any, text: str, *, default_slash: str = "mdy") -> list[str]:
    """Settle every COC date field to ISO, in place; returns the log of the
    changes. Works with or without a text layer (a scan settles from the
    strings the reader copied, by their own unambiguous parts and the
    report's convention)."""
    if not isinstance(coc, dict):
        return []
    printed = printed_dates(text)
    convention = slash_convention(printed)
    changed: list[str] = []
    for f in COC_DATE_FIELDS:
        cur = coc.get(f)
        if not isinstance(cur, str) or not cur.strip():
            continue
        new = resolve_coc_date(cur, printed, convention, default_slash=default_slash)
        if new and new != cur:
            coc[f] = new
            changed.append(f"coc.{f}: {cur!r} -> {new!r}")
    return changed


# ── the contract value's VAT basis, from the clause around the figure ─────────
# The client's contracts print ONE figure (article 4, قيمة العقد): "القيمة
# الإجمالية للعقد مبلغ قدره (8,508,534.90) … وتشمل كذلك كافة الرسوم والضرائب
# بما في ذلك ضريبة القيمة المضافة" — VAT-inclusive. The reader mostly files it
# as value_with_vat, but once in four reads put it in value_base. The text
# layer's Arabic is glued and garbled ("فيذلكضريبةالقيمةاملضافة"), yet the
# words survive: a figure whose surrounding clause mentions VAT without an
# exclusion is the VAT-inclusive value; with an exclusion it is the base.
# "ضريبة" itself is lost from some prints; "الضرائب" (taxes) and "المضافة"
# (of القيمة المضافة, also as the ligature-broken "املضافة") survive.
_VAT_WORDS = ("ضريب", "ضرائب", "المضافة", "املضافة", "vat")
_EXCL_WORDS = (
    "غيرشامل", "لاتشمل", "لايشمل", "لاتتضمن", "بدونضريب", "بدونالضريب", "قبلالضريب", "قبلضريب", "خالص", "الضريبةغير",
    "excludingvat", "exclusiveofvat", "excl.vat", "exclvat", "beforevat", "netofvat", "plusvat", "+vat", "vatexcluded", "vatnotincluded",
)
_BASIS_WINDOW = 260


def _windows(norm: str, v: float) -> list[str]:
    """The text around every bounded occurrence of the figure, spaces removed
    (the text layer drops or scatters them)."""
    out: list[str] = []
    for form in amount_forms(v):
        i = norm.find(form)
        while i != -1:
            if _bounded(norm[max(0, i - 1):i + len(form) + 1], form):
                out.append(norm[max(0, i - _BASIS_WINDOW): i + len(form) + _BASIS_WINDOW].replace(" ", ""))
            i = norm.find(form, i + 1)
    return out


def printed_value_basis(norm: str, v: float) -> str | None:
    """"incl" / "excl" when the clause around the printed figure says which
    side of VAT it is; None when the figure is not printed or the clause is
    silent (or contradicts itself between occurrences)."""
    verdicts: set[str] = set()
    for w in _windows(norm, v):
        if not any(t in w for t in _VAT_WORDS):
            continue
        verdicts.add("excl" if any(t in w for t in _EXCL_WORDS) else "incl")
    return verdicts.pop() if len(verdicts) == 1 else None


def _settle_value_basis(con: dict[str, Any], norm: str) -> list[str]:
    """A lone figure filed on the wrong side of VAT moves to the side the
    printed clause names; a lone VAT-inclusive figure gets its base derived
    (statutory 15%), flagged as derived."""
    base, total = _f(con.get("value_base")), _f(con.get("value_with_vat"))
    changed: list[str] = []
    if base > 0 and (total <= 0 or con.get("value_base_derived")) and printed_value_basis(norm, base) == "incl" and total != base:
        # the reader called the printed VAT-inclusive figure the base
        con["value_with_vat"] = base
        con["value_base"] = round(base / (1 + _VAT_RATE), 2)
        con["value_base_derived"] = True
        changed.append(f"contract.value_base: {base!r} -> {con['value_base']!r} (the printed figure includes VAT; value_with_vat = {base!r})")
    elif total > 0 and (base <= 0 or con.get("value_base_derived")) and printed_value_basis(norm, total) == "excl":
        # the reader called a printed pre-VAT figure the VAT-inclusive value
        con["value_base"] = total
        con["value_with_vat"] = 0.0
        con["value_base_derived"] = False
        changed.append(f"contract.value_base: {base!r} -> {total!r} (the printed figure excludes VAT; value_with_vat not printed)")
    return changed


def _restyle(original: str, alt: str) -> str:
    """Give the text-layer token the original's casing when it is the same
    token up to case ("inv-…" back to "INV-…"); digits-only stays as is."""
    if original.lower() == alt.lower():
        return original
    return alt.upper() if any(c.isalpha() for c in alt) and original.isupper() else alt


def _reconcile_coc(coc: dict[str, Any], norm: str) -> list[str]:
    """Same gate as the invoice header, on each arithmetic group of the COC
    on its own: only a group whose printed figures do not add up as read
    (net + VAT = total; contract value + change value = final value), and
    only the single near-variant that makes them add up."""
    changed: list[str] = []
    groups = (
        (coc_claim_consistent, ("claim_amount", "claim_net", "vat_amount")),
        (coc_change_consistent, ("final_contract_value_with_vat", "change_order_value", "contract_value_with_vat")),
    )
    # A decrease prints its change value with a minus that the RTL layout
    # pushes to the far side of the digits ("35,650.00-"), and the reader
    # drops it. The text layer keeps the sign where it is: when every
    # occurrence of the figure is printed negative, the value IS negative.
    change = _f(coc.get("change_order_value"))
    if change > 0 and printed_negative(norm, change):
        changed.append(f"coc.change_order_value: {change!r} -> {-change!r} (printed minus)")
        coc["change_order_value"] = -change
    for consistent, keys in groups:
        if consistent(coc) is not False:
            continue
        for k in keys:
            cur = abs(_f(coc.get(k)))
            if cur <= 0 or contains_amount(norm, cur):
                continue
            sign = -1.0 if _f(coc.get(k)) < 0 else 1.0  # a signed change value keeps its sign
            repairs = [alt for alt in near_amounts(norm, cur) if consistent({**coc, k: sign * alt}) is True]
            if len(repairs) == 1:
                changed.append(f"coc.{k}: {coc.get(k)!r} -> {sign * repairs[0]!r}")
                coc[k] = sign * repairs[0]
                break
    return changed


def _reconcile_invoice(inv: dict[str, Any], norm: str) -> list[str]:
    changed: list[str] = []

    # Lines first: a line whose own arithmetic fails, with exactly one of its
    # three numbers absent from the text and a near-variant that repairs the
    # arithmetic, takes the variant.
    for ln in inv.get("lines") or []:
        if not isinstance(ln, dict) or line_consistent(ln):
            continue
        missing = [k for k in ("amount", "unit_price", "quantity") if _f(ln.get(k)) > 0 and not contains_amount(norm, _f(ln.get(k)))]
        if len(missing) != 1:
            continue
        k = missing[0]
        repairs = [alt for alt in near_amounts(norm, _f(ln.get(k))) if line_consistent({**ln, k: alt})]
        if len(repairs) == 1:
            changed.append(f"invoice.lines[{ln.get('item_code')}].{k}: {ln.get(k)!r} -> {repairs[0]!r}")
            ln[k] = repairs[0]

    # Header totals: only when the invoice does not add up as read, and a
    # single near-variant makes it add up.
    before = invoice_consistent(inv)
    if before is True:
        return changed
    for k in ("total_with_vat", "vat_amount"):
        cur = _f(inv.get(k))
        if cur <= 0 or contains_amount(norm, cur):
            continue
        repairs = [alt for alt in near_amounts(norm, cur) if invoice_consistent({**inv, k: alt}) is True]
        if len(repairs) == 1:
            changed.append(f"invoice.{k}: {cur!r} -> {repairs[0]!r}")
            inv[k] = repairs[0]
            break  # one fix settles the header; the trial already checked it with the new value
    return changed
