"""The printed renderings of a date (extraction/dates.py) and the shared
text folds (extraction/textnorm.py) the witness, the locate and the viewer
agree on."""

from app.services.extraction.dates import as_date, is_date_like, parse_ymd, printed_forms, to_hijri
from app.services.extraction.textnorm import fold_digits, fold_letters, strip_invisible


def test_parse_accepts_iso_and_day_first_in_either_digit_script():
    assert parse_ymd("2025-01-07") == (2025, 1, 7)
    assert parse_ymd("07/01/2025") == (2025, 1, 7)
    assert parse_ymd("٠٧-٠١-٢٠٢٥") == (2025, 1, 7)
    assert parse_ymd("2025/1/7") == (2025, 1, 7)
    assert parse_ymd("18 months") is None
    assert parse_ymd("1446/07/01") == (1446, 7, 1)  # numerically a date; the Hijri reading is the caller's
    assert parse_ymd("13/13/2025") is None
    assert is_date_like("2025-01-01") and not is_date_like("713000.00")
    assert as_date("2025-02-30") is None


def test_printed_forms_cover_every_convention_most_likely_first():
    forms = printed_forms("2025-01-07")
    assert forms[0] == "2025-01-07"
    # Saudi day-first before the D365 month-first, padded before unpadded
    assert forms.index("07/01/2025") < forms.index("2025/01/07") < forms.index("01/07/2025") < forms.index("7/1/2025")
    assert "7 January 2025" in forms and "January 7, 2025" in forms and "7th January 2025" in forms and "7 Jan 2025" in forms
    assert "7 يناير 2025" in forms and "07 كانون الثاني 2025" in forms
    # no space-separated numerics: "7 1 2025" would normalise to the amount 712025
    assert not any(f[0].isdigit() and " " in f and f.split(" ")[1][0].isdigit() for f in forms)
    assert printed_forms("18 months") == ()
    assert printed_forms("") == ()


def test_printed_forms_include_the_umm_al_qura_hijri_date():
    assert to_hijri(2025, 1, 1) == (1446, 7, 1)  # 1 Rajab 1446
    forms = printed_forms("2025-01-01")
    assert "01/07/1446" in forms and "1446/7/1" in forms and "1 رجب 1446" in forms
    # a Gregorian-only page still gets its own forms first
    assert forms.index("01/01/2025") < forms.index("01/07/1446")


def test_shared_folds():
    assert fold_digits("٢٠٢٥/٠١/٠١") == "2025/01/01"
    assert fold_digits("٧٬٠١٧٫١٠") == "7,017.10"
    assert strip_invisible("01‏/‏01‏/‏2025﻿") == "01/01/2025"
    assert strip_invisible("‫الرياض‬") == "الرياض"
    assert fold_letters("شرکة") == "شركة" and fold_letters("أبريل") == "ابريل" and fold_letters("شـَركة") == "شركة"
    assert fold_letters("شہر ميلادي من تاریخ") == "شهر ميلادي من تاريخ"  # the OCR's Persian heh / yeh on the client contract
    assert fold_letters("على") == "على"  # yeh-maqsura is a different word, never folded
