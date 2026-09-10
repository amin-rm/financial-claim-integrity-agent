"""The focused BoQ pass: where the BoQ pages come from, how two passes merge,
and the decision rule that never leaves fewer rows than the wide read."""

from pathlib import Path

from app.services.extraction import boq_pass, gpt_vision as gv


def _row(code, price, qty, page, amount=0.0, desc="بند"):
    return {"item_code": code, "description_ar": desc, "description_en": "", "unit": "", "unit_price": price, "quantity": qty, "page": page, **({"amount": amount} if amount else {})}


PROSE = "المادة الأولى: يلتزم المتعاقد بتنفيذ الأعمال وفق الشروط والمواصفات المرفقة بهذا العقد " * 12
TABLE_A = "البند م وحدة القياس سعر الوحدة الكمية 1 تطوير الأنظمة 55,000.00 36 1,980,000.00 2 صيانة الشبكة 40,000.00 12 480,000.00 3 قواعد البيانات 52,000.00 6 312,000.00 1010 2020 3030 4040"
TABLE_B = "4 الدعم الفني 53,000.00 12 636,000.00 المجموع 3,408,000.00 الإجمالي شامل الضريبة 3,919,200.00 5050 6060 7070 8080 9090 1234 5678"
DENSE_NEIGHBOUR = "5 التدريب 48,000.00 3 144,000.00 6 التوثيق 53,000.00 2 106,000.00 " + "1111 2222 3333 4444 5555 6666 " * 3


def test_select_pages_unites_cited_pages_price_anchors_and_dense_neighbours():
    texts = [PROSE, PROSE, TABLE_A, TABLE_B, DENSE_NEIGHBOUR, PROSE, TABLE_A, PROSE]
    # the wide read cited page 3 only and read three of its rows
    rows = [_row("1", 55000.0, 36, 3), _row("2", 40000.0, 12, 3), _row("3", 52000.0, 6, 3)]
    pages = boq_pass.select_pages(rows, texts)
    # 3 cited; 7 prints the same three prices (the booklet's copy of the table);
    # 4 is a dense neighbour of 3; 5 a dense neighbour of 4; never the prose
    assert pages == [3, 4, 5, 7]
    # two shared prices are not an anchor (a payment schedule repeats a couple)
    assert 7 not in boq_pass.select_pages(rows[:2], texts)
    # a scan: no text layer — the cited pages alone
    assert boq_pass.select_pages(rows, []) == [3]
    # nothing cited, nothing priced: nothing to read
    assert boq_pass.select_pages([], texts) == []
    # one shared price is not an anchor (a unit price recurs across a contract)
    one = [_row("1", 55000.0, 36, 3)]
    assert 7 not in boq_pass.select_pages(one, [PROSE, PROSE, TABLE_A, PROSE, PROSE, PROSE, "x 55,000.00 y 1000 2000 3000", PROSE])


def test_units_pair_consecutive_pages_only():
    assert boq_pass._units([3, 4, 5, 7, 9, 10]) == [[3, 4], [5], [7], [9, 10]]


def test_merge_passes_keeps_dropped_rows_and_settles_a_disagreement_by_the_page_text():
    norm = boq_pass.text_layer.normalize(TABLE_A + " " + TABLE_B)
    a = [_row("1", 55000.0, 36, 3), _row("2", 40000.0, 12, 3), _row("3", 52000.0, 6, 4)]
    b = [_row("1", 55000.0, 36, 3), _row("2", 4000.0, 12, 3), _row("4", 53000.0, 12, 4)]  # dropped a zero on row 2, missed row 3, saw row 4
    out = boq_pass.merge_passes(a, b, norm)
    assert [r["item_code"] for r in out] == ["1", "2", "3", "4"]
    assert next(r for r in out if r["item_code"] == "2")["unit_price"] == 40000.0  # the printed figure
    # a disagreement nothing witnesses: the first pass stands
    out = boq_pass.merge_passes([_row("9", 111.0, 1, 3)], [_row("9", 222.0, 1, 3)], "")
    assert out[0]["unit_price"] == 111.0
    # digit script never splits a row: ٦.١٠ is 6.10
    out = boq_pass.merge_passes([_row("6.10", 5.0, 1, 3)], [_row("٦.١٠", 5.0, 1, 3)], "")
    assert len(out) == 1


def test_rows_from_raw_rebases_unit_relative_pages_and_drops_headers():
    raw = {"is_boq": True, "boq": [
        {"item_code": "1", "description_ar": "قسم", "unit_price": 0, "quantity": 0, "page": 1},        # a section header: no price, no quantity
        {"item_code": 6.1, "description_ar": "بند", "unit_price": 10.0, "quantity": 2, "amount": 20.0, "page": 2},
        {"item_code": "7", "description_ar": "بند", "unit_price": 5.0, "quantity": 1, "page": 9},       # page out of range -> first page of the unit
    ], "printed_total_base": 25.0, "printed_total_with_vat": 0}
    rows, base, vat, is_boq = boq_pass._rows_from_raw(raw, [43, 44])
    assert [(r["item_code"], r["page"]) for r in rows] == [("6.1", 44), ("7", 43)]
    assert base == 25.0 and vat == 0.0 and is_boq is True


def test_total_matches_accepts_the_printed_grand_total_excl_or_incl_vat():
    rows = [_row("1", 55000.0, 36, 3, amount=1980000.0), _row("2", 40000.0, 12, 3)]
    assert boq_pass.total_matches(rows, 2460000.0, 0.0)
    assert boq_pass.total_matches(rows, 0.0, 2829000.0)  # 2,460,000 x 1.15
    assert not boq_pass.total_matches(rows, 2500000.0, 0.0)
    assert not boq_pass.total_matches(rows, 0.0, 0.0)
    assert not boq_pass.total_matches([], 0.0, 0.0)


def _merged(rows):
    return {"docs": {"boq": rows, "contract": {"contract_no": "C-1", "page": 2}}, "anchors": {}}


def test_refine_replaces_the_wide_rows_on_the_boq_pages_when_the_print_confirms_them(monkeypatch):
    texts = [PROSE, PROSE, TABLE_A, TABLE_B, PROSE]
    monkeypatch.setattr(boq_pass, "page_text_layers", lambda path: texts)
    asked: list[list[int]] = []

    def fake_read(path, pages, texts_, client):
        asked.append(pages)
        return {"rows": [_row("1", 55000.0, 36, 3), _row("2", 40000.0, 12, 3), _row("3", 52000.0, 6, 4), _row("4", 53000.0, 12, 4)],
                "printed_total_base": 3408000.0, "printed_total_with_vat": 0.0, "is_boq": True}

    monkeypatch.setattr(boq_pass, "read_boq_pages", fake_read)
    # a slipped zero on row 2, page 4 never read, and a recap row the wide read placed on page 12
    wide = [_row("1", 55000.0, 36, 3), _row("2", 4000.0, 12, 3), _row("99", 1.0, 1, 12)]
    out = boq_pass.refine(Path("contract.pdf"), _merged(wide), client=None)
    codes = {r["item_code"]: r for r in out["docs"]["boq"]}
    assert asked == [[3, 4, 12]]  # every cited page is read, page 4 joins as the dense neighbour
    # the focused table sums to the printed total: it IS the BoQ, and the recap row on p.12 goes
    assert set(codes) == {"1", "2", "3", "4"}
    assert codes["2"]["unit_price"] == 40000.0 and "amount" not in codes["2"]
    assert out["docs"]["contract"] == {"contract_no": "C-1", "page": 2}  # nothing else touched


def test_refine_keeps_wide_rows_on_pages_beyond_the_read_cap(monkeypatch):
    """A BoQ longer than the page cap: the cited pages past the cap are not
    re-read, and the wide read's rows there stay."""
    monkeypatch.setattr(boq_pass, "page_text_layers", lambda path: [])
    wide = [_row(str(i), 10.0 * i, 1, 30 + i) for i in range(1, 27)]  # 26 rows on 26 pages, cap is 24
    asked: list[list[int]] = []

    def fake_read(path, pages, texts, client):
        asked.append(pages)
        return {"rows": [_row(str(i), 10.0 * i, 1, 30 + i) for i in range(1, 25)], "printed_total_base": 0.0, "printed_total_with_vat": 0.0, "is_boq": True}

    monkeypatch.setattr(boq_pass, "read_boq_pages", fake_read)
    out = boq_pass.refine(Path("contract.pdf"), _merged(list(wide)), client=None)
    assert asked == [list(range(31, 55))] and len(out["docs"]["boq"]) == 26


def test_refine_keeps_the_wide_read_when_the_focused_pass_has_fewer_rows_and_no_total(monkeypatch):
    monkeypatch.setattr(boq_pass, "page_text_layers", lambda path: [])
    wide = [_row("1", 55000.0, 36, 3), _row("2", 40000.0, 12, 3), _row("3", 52000.0, 6, 3)]
    monkeypatch.setattr(boq_pass, "read_boq_pages", lambda *a, **k: {"rows": [_row("1", 55000.0, 36, 3)], "printed_total_base": 0.0, "printed_total_with_vat": 0.0, "is_boq": True})
    out = boq_pass.refine(Path("scan.pdf"), _merged(list(wide)), client=None)
    assert out["docs"]["boq"] == wide
    # at least as many rows, no total: the focused table wins (it is the table-only read)
    same = [_row("1", 55000.0, 36, 3), _row("2", 40000.0, 12, 3), _row("3", 52000.0, 6, 3)]
    monkeypatch.setattr(boq_pass, "read_boq_pages", lambda *a, **k: {"rows": same, "printed_total_base": 0.0, "printed_total_with_vat": 0.0, "is_boq": True})
    assert len(boq_pass.refine(Path("scan.pdf"), _merged(list(wide)), client=None)["docs"]["boq"]) == 3
    # not a BoQ, or nothing read, or nothing to locate by: unchanged
    monkeypatch.setattr(boq_pass, "read_boq_pages", lambda *a, **k: {"rows": [], "printed_total_base": 0.0, "printed_total_with_vat": 0.0, "is_boq": False})
    assert boq_pass.refine(Path("scan.pdf"), _merged(list(wide)), client=None)["docs"]["boq"] == wide
    monkeypatch.setattr(boq_pass, "read_boq_pages", lambda *a, **k: None)
    assert boq_pass.refine(Path("scan.pdf"), _merged(list(wide)), client=None)["docs"]["boq"] == wide
    assert boq_pass.refine(Path("scan.pdf"), _merged([]), client=None)["docs"]["boq"] == []


def test_hint_text_prefers_the_text_layer_and_falls_back_to_the_page_ocr_for_a_scan(monkeypatch):
    from app.services.extraction import locate

    calls: list[int] = []
    monkeypatch.setattr(locate, "page_text", lambda path, page: calls.append(page) or TABLE_A)
    assert boq_pass._hint_text(Path("c.pdf"), [3], [PROSE, PROSE, TABLE_A]) == TABLE_A and calls == []
    assert boq_pass._hint_text(Path("c.pdf"), [3, 4], []) == TABLE_A + "\n" + TABLE_A and calls == [3, 4]
    monkeypatch.setattr(locate, "page_text", lambda path, page: (_ for _ in ()).throw(RuntimeError("CU not configured")))
    assert boq_pass._hint_text(Path("c.pdf"), [3], []) == ""


def test_reader_runs_the_pass_only_for_contract_files_and_survives_its_failure(monkeypatch):
    calls: list[str] = []

    def fake_refine(path, merged, client):
        calls.append(path.name)
        if path.name == "boom.pdf":
            raise RuntimeError("boom")
        merged["docs"]["boq"] = [_row("1", 1.0, 1, 1)]
        return merged

    monkeypatch.setattr(boq_pass, "refine", fake_refine)
    merged = gv._boq_pass(Path("contract.pdf"), "contract_boq", _merged([]), client=None)
    assert merged["docs"]["boq"] and calls == ["contract.pdf"]
    assert gv._boq_pass(Path("inv.pdf"), "invoice", _merged([]), client=None)["docs"]["boq"] == [] and calls == ["contract.pdf"]
    assert gv._boq_pass(Path("boom.pdf"), "contract_boq", _merged([]), client=None)["docs"]["boq"] == []
    monkeypatch.setattr(gv.get_settings(), "gpt_vision_boq_pass", False)
    try:
        gv._boq_pass(Path("contract.pdf"), "contract_boq", _merged([]), client=None)
    finally:
        monkeypatch.setattr(gv.get_settings(), "gpt_vision_boq_pass", True)
    assert calls == ["contract.pdf", "boom.pdf"]
