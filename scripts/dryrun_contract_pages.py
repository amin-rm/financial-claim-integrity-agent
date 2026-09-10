"""Dry run for contract page retrieval — measured 2026-09-10 on four client
contracts (RFQ25-053, RFQ25-088, RFQ24-046, RFQ24-205; 92-118 pages each),
against the pages the live reads cited. NO production code depends on this.

FINDINGS (why targeted retrieval was NOT built):
- Each file is a bundle: the contract (printed "X of N"), loose pages (cover,
  data page, BoQ, annexes, blanks, scanned signature pages), the tender
  booklet (its own "X of N"), more annexes, a third numbered document.
- The contract's penalty article DELEGATES the penalty schedule to the
  booklet ("according to the terms booklet no. …") in 3 of 4 contracts; the
  per-day / per-deliverable penalties the reads extracted sit in the booklet
  and in a local-content annex on loose pages. Reading the contract segment
  + loose pages only (tier 1, ~45-55% of pages) drops them.
- Index-mapped retrieval over BOTH numbered documents (tier 2, ~52-59% of
  pages) still misses 1-3 cited penalty pages per contract: the 30% local-
  content penalty lives in an article titled "local content" (topic
  classifier says 'other'), a booklet penalty table sits under a scope-like
  heading, and annex pages with rich text carry no digit anchor.
- Arabic words in the text layer are unreliable anchors (reversed word
  order, glued letters); digits (footers, amounts, prices) are exact.
Conclusion: on this template the pages that matter are spread across every
document of the bundle; skipping ~45% of pages costs a silently dropped
clause. The reader stays full-read; speed comes from the per-claim read reuse
and (if wanted) a contract-only cache across periodic claims.

Usage: cd backend && PYTHONPATH=. .venv/Scripts/python.exe ../scripts/dryrun_contract_pages.py
Needs the client folders with _run.json (scripts/pull_claim.py) and Azure
OpenAI creds in backend/.env (one index read per numbered document, cached
next to this script as index_*.json).
"""
from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path

import pypdfium2 as pdfium

from app.services.extraction.gpt_vision import call_json, make_client, render_pages, vision_model
from app.services.extraction.textnorm import fold_digits

HERE = Path(__file__).resolve().parent / ".dryrun_cache"
HERE.mkdir(exist_ok=True)
ROOT = Path("../supporting_docs/test_scenarios/real docs from client")
CASES = {
    "VRM-900001": "RFQ25-053.pdf",
    "VRM-900004": "RFQ25-088 _4_.pdf",
    "VRM-900005": "RFQ24-046.pdf",
    "VRM-900012": "RFQ24-205 _4_ _1_.pdf",
}
THIN = 200
LEADERS = 6
TOPICS = ["contract_value", "term_duration", "penalties", "delay", "payments", "deductions", "guarantees", "termination", "scope", "definitions", "other"]
WANTED = {"contract_value", "term_duration", "penalties", "delay", "payments", "deductions"}
FOOTER = re.compile(r"(\d{1,3})\s*من\s*(\d{1,3})")

INDEX_SYSTEM = f"""You are reading the TABLE OF CONTENTS page(s) of a Saudi government contract (Arabic).
Return ONLY JSON: {{"articles": [{{"title_ar": "", "printed_page": 0, "topics": []}}]}}
One entry per line of the index that carries a page number, in order, with the printed
page number exactly as shown (digits). topics = every applicable value from
{json.dumps(TOPICS)} — be generous: an article about delay penalties gets both
"penalties" and "delay"; payment terms / deductions / guarantees likewise. Never invent entries."""


def page_texts(path: Path) -> list[str]:
    pdf = pdfium.PdfDocument(str(path))
    try:
        return [fold_digits(pdf[i].get_textpage().get_text_range() or "") for i in range(len(pdf))]
    finally:
        pdf.close()


def footer(text: str) -> tuple[int, int] | None:
    m = FOOTER.search(text[:400]) or FOOTER.search(text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def segments(texts: list[str]) -> list[dict]:
    """Numbered documents inside the file: maximal runs of pages whose footer
    reads 'X of N' with the same N and X increasing by one. Word order in the
    text layer is reversed, so (N, X) and (X, N) are both accepted; N is the
    value that stays constant along the run."""
    segs: list[dict] = []
    cur: dict | None = None
    for i, t in enumerate(texts):
        pg = i + 1
        f = footer(t) if len(t.strip()) >= THIN else None
        placed = False
        if f and cur:
            a, b = f
            n = cur["total"]
            x = b if a == n else a if b == n else None
            if x is not None and x == cur["last_printed"] + 1:
                cur["pages"].append(pg)
                cur["printed"][pg] = x
                cur["last_printed"] = x
                placed = True
        if not placed and f:
            a, b = f
            # a fresh run: the printed page is the smaller number (1 or 2), the total the larger
            x, n = (a, b) if a < b else (b, a)
            if x <= 3 and n >= 4:
                cur = {"total": n, "pages": [pg], "printed": {pg: x}, "last_printed": x}
                segs.append(cur)
                placed = True
        if not placed and cur and f is None:
            cur = None  # a loose page ends the run
    return [s for s in segs if len(s["pages"]) >= 3]


def read_index(client, cid: str, path: Path, pages: list[int]) -> list[dict]:
    cache = HERE / f"index_{cid}_{'-'.join(map(str, pages))}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    content = []
    for data, mime in [img for p in pages for img in render_pages(path, p - 1, p, dpi=150)]:
        content.append({"type": "input_image", "image_url": f"data:{mime};base64,{base64.standard_b64encode(data).decode('ascii')}", "detail": "high"})
    content.append({"type": "input_text", "text": "Return ONLY the JSON object."})
    raw = call_json(client, system=INDEX_SYSTEM, content=content, model=vision_model(), effort="low", max_tokens=4000)
    arts = [a for a in (raw.get("articles") or []) if isinstance(a, dict)]
    cache.write_text(json.dumps(arts, ensure_ascii=False, indent=1), encoding="utf-8")
    return arts


def cited_pages(run: dict, contract_file: str) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}

    def walk(o, path=""):
        if isinstance(o, dict):
            if "page" in o and str(o.get("source_file", "")) == contract_file and int(o.get("page") or 0) > 0:
                out.setdefault(re.sub(r"\[\d+\]", "[]", path), set()).add(int(o["page"]))
            for k, v in o.items():
                walk(v, f"{path}.{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")

    walk(run.get("extracted") or {})
    return out


def price_forms(v: float) -> list[str]:
    forms = [f"{v:.2f}", f"{v:,.2f}"]
    if float(v).is_integer():
        forms += [f"{int(v)}", f"{int(v):,}"]
    return forms


def invoice_anchors(run: dict) -> list[str]:
    inv = (run.get("extracted") or {}).get("invoice") or {}
    out: list[str] = []
    for ln in inv.get("lines") or []:
        code = str(ln.get("item_code") or "").strip()
        if len(fold_digits(code)) >= 3 and re.search(r"\d", fold_digits(code)):
            out.append(fold_digits(code))
        up = ln.get("unit_price")
        if up and float(up) >= 100:
            out += price_forms(float(up))
    return out


def main() -> None:
    client = make_client()
    summary = []
    for cid, fname in CASES.items():
        folder = ROOT / cid
        path = folder / fname
        run = json.loads((folder / "_run.json").read_text(encoding="utf-8"))
        texts = page_texts(path)
        n = len(texts)
        chars = [len(t.strip()) for t in texts]
        digits = [len(re.findall(r"\d", t)) for t in texts]
        segs = segments(texts)
        numbered = {p for s in segs for p in s["pages"]}
        loose = [p for p in range(1, n + 1) if p not in numbered]
        no_text = [p for p in loose if chars[p - 1] < THIN]
        contract = segs[0] if segs else None
        cpages = contract["pages"] if contract else []
        index_pages = [p for p in cpages if len(re.findall(r"\.{4,}", texts[p - 1])) >= LEADERS]
        before = [p for p in loose if cpages and p < cpages[0]]  # cover + contract data page
        anchors = invoice_anchors(run)
        hits = sorted({p for p in loose if chars[p - 1] >= THIN for a in anchors if a in texts[p - 1]})
        boq_pages = sorted({q for p in hits for q in (p - 1, p, p + 1) if 1 <= q <= n and q in loose})
        dense = sorted((p for p in loose if chars[p - 1] >= THIN), key=lambda p: -digits[p - 1])[:3]
        # TIER 1: the contract segment whole + every loose page (cover, data, BoQ, appendices, blanks, scans)
        tier1 = sorted(set(cpages) | set(loose)) if contract else list(range(1, n + 1))
        # TIER 2: contract header/index + mapped articles + loose pages that are thin, anchored, dense, or before the contract
        picked = []
        art_pages: set[int] = set()
        all_index: list[int] = []
        firsts: list[int] = []
        articles = []
        for seg in segs:  # EVERY numbered document: the contract delegates its penalty schedule to the booklet
            seg_index = [p for p in seg["pages"] if len(re.findall(r"\.{4,}", texts[p - 1])) >= LEADERS]
            if not seg_index:
                continue
            all_index += seg_index
            firsts.append(seg["pages"][0])
            arts = read_index(client, cid, path, seg_index)
            articles += arts
            by_printed = {v: k for k, v in seg["printed"].items()}
            for i, a in enumerate(arts):
                topics = set(a.get("topics") or [])
                try:
                    start = int(a.get("printed_page") or 0)
                except (TypeError, ValueError):
                    continue
                if not topics & WANTED or start <= 0:
                    continue
                nxt = next((int(b.get("printed_page") or 0) for b in arts[i + 1 :] if int(b.get("printed_page") or 0) > start), start)
                pdf_pages = [by_printed[p] for p in range(start, nxt + 1) if p in by_printed]
                art_pages.update(pdf_pages)
                picked.append((str(a.get("title_ar", ""))[:36], start, nxt, pdf_pages))
        if articles:
            tier2 = sorted(set(before) | set(firsts) | set(all_index) | art_pages | set(no_text) | set(boq_pages) | set(dense))
        else:
            tier2 = tier1
        # which index titles cover a cited page tier 2 still misses (to see what topic the classifier lacks)
        titles_at: dict[int, list[str]] = {}
        for seg in segs:
            by_printed = {v: k for k, v in seg["printed"].items()}
            seg_arts = [a for a in articles if int(a.get("printed_page") or 0) in by_printed]
            for a in seg_arts:
                titles_at.setdefault(by_printed[int(a["printed_page"])], []).append(f"{a.get('title_ar', '')[:30]}{sorted(a.get('topics') or [])}")
        cited = cited_pages(run, fname)
        all_cited = sorted({p for s in cited.values() for p in s})
        miss1 = [p for p in all_cited if p not in tier1]
        miss2 = [p for p in all_cited if p not in tier2]
        print(f"\n==== {cid} {fname}  pages={n}")
        for k, s in enumerate(segs):
            print(f"  segment {k}: pdf {s['pages'][0]}-{s['pages'][-1]} = printed 1..{s['total']} ({len(s['pages'])} pages)")
        print(f"  loose pages ({len(loose)}): {loose}")
        print(f"  no-text/thin: {no_text} | before contract: {before} | index: {index_pages}")
        print(f"  BoQ anchors {len(anchors)} -> hit pages {hits} -> read {boq_pages}; densest loose {dense}")
        print(f"  articles in index: {len(articles)}; picked {len(picked)} -> {sorted(art_pages)}")
        for t, s, e, pp in picked:
            print(f"     printed {s}-{e} -> pdf {pp}  {t}")
        print(f"  cited by live run: {json.dumps({k: sorted(v) for k, v in cited.items()}, ensure_ascii=False)}")
        print(f"  TIER 1: {len(tier1)}/{n}  missed: {miss1}")
        print(f"  TIER 2: {len(tier2)}/{n}  missed: {miss2}\n     {tier2}")
        for p in miss2:
            near = {q: titles_at[q] for q in range(p - 2, p + 1) if q in titles_at}
            print(f"     missed p{p}: articles starting nearby -> {json.dumps(near, ensure_ascii=False)[:300]}")
        summary.append((cid, n, len(tier1), len(tier2), miss1, miss2))
    print("\n==== summary")
    for cid, n, t1, t2, m1, m2 in summary:
        print(f"  {cid}: {n} pages -> tier1 {t1} ({100 * t1 // n}%), tier2 {t2} ({100 * t2 // n}%); missed tier1 {m1} tier2 {m2}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
