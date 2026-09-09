"""Every way a page can print the date the reader recorded.

The reader and the rules speak ISO ("2025-01-01"); no page does. A contract
prints 01/01/2025 or 2025/1/1 with a "م" glued on, the D365 completion
certificate prints month-first 01/01/2025, a scanned minutes prints
١/١/٢٠٢٥ or "1 يناير 2025م", and a letter may carry only the Hijri date
(١٤٤٦/٧/١هـ). The evidence viewer and the OCR locate need the printed forms
to find the value on the page; this module enumerates them, in the order
they should be tried — the day-first convention Saudi documents use before
the month-first one the D365 report prints — so the first hit is the
likeliest reading.

The Hijri forms come from the Umm al-Qura calendar (hijridate), the one
Saudi documents are dated in. Python does the calendar arithmetic — never
the model (the v4 rule the prequalification agent settled on).
"""

from __future__ import annotations

import datetime as _dt
import re
from functools import lru_cache

from app.services.extraction.textnorm import fold_digits, strip_invisible

try:
    from hijridate import Gregorian as _Gregorian

    HIJRI_OK = True
except Exception:  # pragma: no cover — optional dependency
    _Gregorian = None  # type: ignore[assignment]
    HIJRI_OK = False

_ISO = re.compile(r"^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s*$")
_DMY = re.compile(r"^\s*(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\s*$")

_EN_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
# Gulf press convention first (what Saudi documents print), the Levantine
# names after it — a contractor's letter may use either.
_AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
_AR_MONTHS_LEVANT = ("كانون الثاني", "شباط", "آذار", "نيسان", "أيار", "حزيران", "تموز", "آب", "أيلول", "تشرين الأول", "تشرين الثاني", "كانون الأول")
_HIJRI_MONTHS = ("محرم", "صفر", "ربيع الأول", "ربيع الآخر", "جمادى الأولى", "جمادى الآخرة", "رجب", "شعبان", "رمضان", "شوال", "ذو القعدة", "ذو الحجة")
_HIJRI_MONTHS_ALT = {3: "ربيع الثاني", 5: "جمادى الأول", 6: "جمادى الثانية"}

# No space-separated numeric form: "1 1 2025" normalises to the digit run
# "112025", which is also the amount 112,025.
_SEPS = ("/", "-", ".")


def parse_ymd(value: str) -> tuple[int, int, int] | None:
    """(year, month, day) of an ISO or day-first printed date with a
    four-digit year; None for anything else (a duration, a Hijri date,
    prose). Arabic-Indic digits are accepted."""
    s = strip_invisible(fold_digits(str(value or "")))
    m = _ISO.match(s)
    if m:
        y, mo, d = (int(g) for g in m.groups())
    else:
        m = _DMY.match(s)
        if not m:
            return None
        d, mo, y = (int(g) for g in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= 31 and 1000 <= y <= 9999):
        return None
    return y, mo, d


def is_date_like(value: str) -> bool:
    return parse_ymd(value) is not None


def to_hijri(y: int, m: int, d: int) -> tuple[int, int, int] | None:
    """Umm al-Qura Hijri (year, month, day) of a Gregorian date; None when
    the converter is missing or the date is outside its tables."""
    if not HIJRI_OK:
        return None
    try:
        h = _Gregorian(y, m, d).to_hijri()
        return h.year, h.month, h.day
    except Exception:
        return None


def _numeric_forms(y: int, m: int, d: int, orders: tuple[str, ...]) -> list[str]:
    """`orders` are "dmy" / "ymd" / "mdy"; every separator, padded then
    unpadded (a page prints 01/07/2025 or 1/7/2025, never mixed)."""
    out: list[str] = []
    for padded in (True, False):
        dd = f"{d:02d}" if padded else str(d)
        mm = f"{m:02d}" if padded else str(m)
        parts = {"dmy": (dd, mm, str(y)), "ymd": (str(y), mm, dd), "mdy": (mm, dd, str(y))}
        for order in orders:
            for sep in _SEPS:
                out.append(sep.join(parts[order]))
    return out


def _named_forms(d: int, names: tuple[str, ...], y: int, *, english: bool) -> list[str]:
    out: list[str] = []
    for name in names:
        out += [f"{d} {name} {y}", f"{d:02d} {name} {y}"]
        if english:
            out += [f"{name} {d}, {y}", f"{name} {d} {y}", f"{d}{_ordinal(d)} {name} {y}", f"{d} {name[:3]} {y}", f"{name[:3]} {d}, {y}"]
    return out


def _ordinal(d: int) -> str:
    if 11 <= d % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(d % 10, "th")


@lru_cache(maxsize=512)
def printed_forms(value: str) -> tuple[str, ...]:
    """The renderings of `value` a page may print, most likely first: the
    value as given, day-first numerics, year-first, month-first, month
    names (English, Arabic), then the Hijri date in numerics and names.
    Empty when `value` is not a calendar date."""
    p = parse_ymd(value)
    if p is None:
        return ()
    y, m, d = p
    forms: list[str] = [str(value).strip()]
    forms += _numeric_forms(y, m, d, ("dmy", "ymd", "mdy"))
    forms += _named_forms(d, (_EN_MONTHS[m - 1],), y, english=True)
    forms += _named_forms(d, (_AR_MONTHS[m - 1], _AR_MONTHS_LEVANT[m - 1]), y, english=False)
    h = to_hijri(y, m, d)
    if h:
        hy, hm, hd = h
        forms += _numeric_forms(hy, hm, hd, ("dmy", "ymd"))
        names = (_HIJRI_MONTHS[hm - 1],) + ((_HIJRI_MONTHS_ALT[hm],) if hm in _HIJRI_MONTHS_ALT else ())
        forms += _named_forms(hd, names, hy, english=False)
    seen: set[str] = set()
    out: list[str] = []
    for f in forms:
        if f and f not in seen:
            seen.add(f)
            out.append(f)
    return tuple(out)


def as_date(value: str) -> _dt.date | None:
    p = parse_ymd(value)
    if p is None:
        return None
    try:
        return _dt.date(*p)
    except ValueError:
        return None
