"""The one normalisation every text matcher shares.

Three places compare a value the reader produced against text taken from a
page — the text-layer witness (text_layer.py), the OCR locate (locate.py)
and, mirrored in TypeScript, the viewer's highlighter — and they must agree
on what "the same text" means, or a value the witness confirms is one the
viewer cannot find. The folds live here once:

  • Arabic-Indic and Persian digits → ASCII, the Arabic decimal mark → ".";
  • invisible format characters dropped — bidi marks, zero-width joiners,
    the BOM: born-digital Arabic PDFs wrap numbers and dates in them, and
    they survive NFKC (they are format characters, not compatibility ones);
  • presentation forms folded (NFKC), tatweel and harakat dropped;
  • Perso-Arabic letter variants unified (kaf / yeh / hamza'd alef) — the
    yeh-maqsura is deliberately NOT folded, it changes real words (على/علي).
"""

from __future__ import annotations

import re
import unicodedata

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
AR_DECIMAL = str.maketrans({"٫": ".", "٬": ","})

# Bidi controls (U+200B–U+200F, U+202A–U+202E, U+2066–U+2069), the word
# joiner block (U+2060–U+2064), the BOM and the Arabic letter mark (U+061C).
FORMAT_CHARS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u061c]")

# tatweel/kashida (U+0640) + harakat (U+064B–U+0652) + superscript alef (U+0670)
MARKS = re.compile("[\u0640\u064b-\u0652\u0670]")

# Persian kaf / yeh, hamza'd alefs, and the heh variants (heh goal U+06C1,
# U+06C0, ae U+06D5) OCR emits for a final heh in "شہر" / "بہذا".
AR_LETTERS = str.maketrans("کیأإآٱہۀە", "كياااا" + "ههه")


def fold_digits(s: str) -> str:
    """Arabic-Indic / Persian digits → ASCII; the Arabic decimal and
    thousands marks → their Latin counterparts."""
    return (s or "").translate(AR_DIGITS).translate(AR_DECIMAL)


def strip_invisible(s: str) -> str:
    return FORMAT_CHARS.sub("", s or "")


def fold_letters(s: str) -> str:
    """NFKC, then the Arabic folds that NFKC does not do (letter variants,
    tatweel, harakat). Digits and punctuation pass through untouched."""
    s = unicodedata.normalize("NFKC", s or "")
    return MARKS.sub("", s.translate(AR_LETTERS))
