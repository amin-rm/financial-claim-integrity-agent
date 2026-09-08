"""The D365 completion certificate prints its slash dates month-first
(07/06/2026 = 6 July) and its signature-block dash dates day-first
(06-07-2026). The reader copies the strings as printed; the order is settled
in code from the print itself — never by a day-first guess."""

from app.services.extraction import gpt_vision as gv
from app.services.extraction import text_layer as tl

# The four distinct client prints of 2026-09-08, reduced to their dates in
# the order the text layer yields them (header, contract start, contract end,
# site handover, signature dates). Values are the real prints' dates; the
# identifiers are placeholders.
CLIENT_PRINTS = {
    # header 08/18 is unambiguous (18 > 12)
    "A": "08/18/2026 :التاريخ\n14,950,000.00 09/11/2026 09/10/2025 RFQ00/000\n09/11/2025 2000000\n18-08-2026 : التاريخ 18-08-2026 : التاريخ\nCOC-000000000",
    # 07/26 unambiguous
    "B": "07/26/2026 :التاريخ\n12,000,000.00 07/13/2028 12/17/2025 RFQ00/000\n01/14/2026 2000000\n26-07-2026 : التاريخ 26-07-2026 : التاريخ",
    # every slash date ambiguous (08/11, 11/20 is not: 20 > 12) — but 11-08 in the signature block restates 08/11
    "C": "08/11/2026 :التاريخ\n8,555,000.00 09/20/2027 11/20/2025 RFQ00/000\n01/20/2026 2000000\n11-08-2026 : التاريخ 11-08-2026 : التاريخ",
    # header 07/06 ambiguous, contract dates 07/01 and 11/11 ambiguous, handover 01/01 — only the dash 06-07-2026 decides
    "D": "07/06/2026 :التاريخ\n8,508,534.90 07/01/2026 11/11/2024 RFQ00/000\n01/01/2025 2000000\n13-07-2026 : التاريخ 06-07-2026 : التاريخ",
}


def _settle(text: str, **fields) -> dict:
    coc = {"coc_no": "COC-1", **fields}
    tl.settle_coc_dates(coc, text)
    return coc


def test_every_client_print_is_read_month_first_for_slashes():
    assert tl.slash_convention(tl.printed_dates(CLIENT_PRINTS["A"])) == "mdy"
    assert tl.slash_convention(tl.printed_dates(CLIENT_PRINTS["B"])) == "mdy"
    assert tl.slash_convention(tl.printed_dates(CLIENT_PRINTS["C"])) == "mdy"
    assert tl.slash_convention(tl.printed_dates(CLIENT_PRINTS["D"])) == "mdy"


def test_print_d_settles_the_july_dates_the_reader_used_to_swap():
    # The reader returned 2026-06-07 for the printed 07/06/2026 on two models (2026-09-08).
    coc = _settle(CLIENT_PRINTS["D"], coc_date="07/06/2026", contract_start_date="11/11/2024", contract_end_date="07/01/2026", site_handover_date="01/01/2025")
    assert coc["coc_date"] == "2026-07-06"
    assert coc["contract_end_date"] == "2026-07-01"  # the header's typed deadline — not 7 January
    assert coc["contract_start_date"] == "2024-11-11" and coc["site_handover_date"] == "2025-01-01"


def test_a_model_that_already_reordered_is_put_back_from_the_print():
    coc = _settle(CLIENT_PRINTS["D"], coc_date="2026-06-07", contract_end_date="2026-01-07")
    assert coc["coc_date"] == "2026-07-06" and coc["contract_end_date"] == "2026-07-01"
    # print C: 2026-11-08 was the wrong reading of 08/11/2026 (the signature says 11-08-2026)
    coc = _settle(CLIENT_PRINTS["C"], coc_date="2026-11-08", contract_start_date="11/20/2025", site_handover_date="01/20/2026")
    assert coc == {"coc_no": "COC-1", "coc_date": "2026-08-11", "contract_start_date": "2025-11-20", "site_handover_date": "2026-01-20"}


def test_unambiguous_prints_need_no_cross_check():
    coc = _settle(CLIENT_PRINTS["A"], coc_date="08/18/2026", contract_start_date="09/10/2025", contract_end_date="09/11/2026", site_handover_date="09/11/2025")
    assert (coc["coc_date"], coc["contract_start_date"], coc["contract_end_date"], coc["site_handover_date"]) == ("2026-08-18", "2025-09-10", "2026-09-11", "2025-09-11")
    coc = _settle(CLIENT_PRINTS["B"], coc_date="07/26/2026", contract_end_date="07/13/2028", site_handover_date="01/14/2026")
    assert (coc["coc_date"], coc["contract_end_date"], coc["site_handover_date"]) == ("2026-07-26", "2028-07-13", "2026-01-14")


def test_without_a_text_layer_the_strings_own_parts_and_the_report_convention_decide():
    # A scanned COC: no page text. Unambiguous parts win, a dash date is day-first, an ambiguous slash date follows the D365 convention.
    coc = _settle("", coc_date="07/06/2026", contract_start_date="12/17/2025", contract_end_date="13/07/2026", site_handover_date="06-07-2026")
    assert coc["coc_date"] == "2026-07-06"  # month-first by convention
    assert coc["contract_start_date"] == "2025-12-17"  # 17 > 12: month-first by its own parts
    assert coc["contract_end_date"] == "2026-07-13"  # 13 > 12 first: day-first by its own parts
    assert coc["site_handover_date"] == "2026-07-06"  # dash: day-first


def test_a_day_first_slash_print_is_honoured_when_its_dates_say_so():
    text = "التاريخ 18/08/2026\n15/03/2026 01/09/2025"
    coc = _settle(text, coc_date="18/08/2026", contract_start_date="01/09/2025", contract_end_date="15/03/2026")
    assert (coc["coc_date"], coc["contract_start_date"], coc["contract_end_date"]) == ("2026-08-18", "2025-09-01", "2026-03-15")


def test_synthetic_demo_certificates_are_untouched():
    # The fixture generator prints DD-MM-YYYY headers and ISO contract dates: nothing to reorder.
    text = "05-08-2026 :التاريخ\n2026-02-16 2026-07-16\n16-07-2026\n05-08-2026 05-08-2026"
    coc = _settle(text, coc_date="05-08-2026", contract_start_date="2026-02-16", contract_end_date="2026-07-16", site_handover_date="2026-02-16")
    assert (coc["coc_date"], coc["contract_start_date"], coc["contract_end_date"], coc["site_handover_date"]) == ("2026-08-05", "2026-02-16", "2026-07-16", "2026-02-16")


def test_non_dates_and_empties_are_left_alone():
    coc = _settle(CLIENT_PRINTS["D"], coc_date="", contract_end_date="خلال 18 شهر", site_handover_date="1447/01/01")
    assert coc["coc_date"] == "" and coc["contract_end_date"] == "خلال 18 شهر" and coc["site_handover_date"] == "1447/01/01"
    assert tl.settle_coc_dates(None, CLIENT_PRINTS["D"]) == []


def test_the_reader_keeps_coc_dates_as_printed_until_settled():
    raw = {"coc": {"coc_no": "COC-1", "coc_date": "07/06/2026", "contract_end_date": "07/01/2026", "site_handover_date": "01/01/2025", "page": 1},
           "invoice": {"invoice_no": "INV-1", "invoice_date": "06/07/2026", "page": 1}}
    read = gv.validate_read(raw)
    coc, inv = read["docs"]["coc"], read["docs"]["invoice"]
    assert coc["coc_date"] == "07/06/2026" and coc["contract_end_date"] == "07/01/2026"  # untouched here
    assert inv["invoice_date"] == "2026-07-06"  # every other section stays day-first, as before
    # the focused verify read keeps them raw too
    assert gv._key_values({"coc_date": "07/06/2026", "contract_end_date": "07/01/2026"}, ("coc_date", "contract_end_date"), raw_dates=True) == {"coc_date": "07/06/2026", "contract_end_date": "07/01/2026"}
    assert gv._key_values({"invoice_date": "06/07/2026"}, ("invoice_date",)) == {"invoice_date": "2026-07-06"}


def test_settle_runs_on_the_read_and_the_handover_anchor_follows(tmp_path):
    unit = gv.Unit(path=tmp_path / "coc.pdf", doc_type="coc")
    settled = {
        "docs": {"coc": {"coc_no": "COC-1", "coc_date": "07/06/2026", "site_handover_date": "01/20/2026"}},
        "anchors": {"site_handover_date": {"date": "2026-01-20", "page": 1, "source_file": "", "document": ""}},
    }
    gv._settle_coc_dates(settled, CLIENT_PRINTS["D"], unit)
    assert settled["docs"]["coc"]["coc_date"] == "2026-07-06" and settled["docs"]["coc"]["site_handover_date"] == "2026-01-20"
    # an anchor the day-first normaliser swapped follows the settled COC value
    settled["docs"]["coc"]["site_handover_date"] = "01/02/2026"
    settled["anchors"]["site_handover_date"]["date"] = "2026-02-01"
    gv._settle_coc_dates(settled, CLIENT_PRINTS["D"], unit)
    assert settled["docs"]["coc"]["site_handover_date"] == "2026-01-02"
    assert settled["anchors"]["site_handover_date"]["date"] == "2026-01-02"
