"""Pre-finance attachment identification: which government/vendor-file
document is each upload, and what identity fields does it carry?

Two readers, one contract:
  * `gpt` engine — GPT vision reads the first pages of every upload directly
    (identity documents carry everything on page 1-2), all uploads in
    parallel, each result cached by file content; classify + lift the
    printed fields + cite the page in ONE call per file.
  * `azure` engine — CU OCR reads, GPT organizes the markdown (the original
    path, kept as fallback).
A deterministic filename heuristic backs both up so a demo upload is never
left unclassified — a wrong-but-visible detection beats a silent "other".
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from openai import OpenAI

from app.core.config import get_settings
from app.domain.models import DetectedAttachment

_CACHE_DIR = Path(__file__).resolve().parents[3] / ".cache" / "gpt_attachments"

logger = logging.getLogger(__name__)

# key -> (label_en, label_ar, filename hints). Keys MUST match the prefinance
# rulepack's `required` list — detection feeds attachments_complete directly.
ATTACHMENT_TYPES: dict[str, tuple[str, str, list[str]]] = {
    "contract": ("Contract", "العقد", ["contract", "عقد"]),
    "boq": ("Bill of Quantities", "جدول الكميات", ["boq", "quantities", "كميات"]),
    "award letter": ("Award letter", "خطاب الترسية", ["award", "ترسية", "trseya"]),
    "work commencement": ("Work commencement minutes", "محضر بدء الأعمال", ["commencement", "بدء", "مباشرة"]),
    "commercial registration": ("Commercial registration", "السجل التجاري", ["commercial", "سجل", "registration"]),
    "zakat certificate": ("Zakat certificate", "شهادة الزكاة", ["zakat", "زكاة", "زكاه"]),
    "gosi certificate": ("GOSI certificate", "شهادة التأمينات الاجتماعية", ["gosi", "تأمينات", "insurance"]),
}

FIELD_KEYS = [
    "vendor_name_ar", "cr_number", "unified_number", "vat_number", "reference_no", "issue_date", "expiry_date",
    # the contract-package documents (award letter, commencement minutes)
    # describe the contract: which one, for how much, for how long, from when
    "contract_no", "award_letter_no", "commencement_date", "contract_value_with_vat", "term_months",
]

# The fields JSON both prompts ask for — identity fields on every document,
# contract fields on the two contract-package documents.
_FIELDS_JSON = """{
  "vendor_name_ar": "", "cr_number": "", "unified_number": "", "vat_number": "",
  "reference_no": "", "issue_date": "", "expiry_date": "",
  "contract_no": "", "award_letter_no": "", "commencement_date": "", "contract_value_with_vat": "", "term_months": ""}"""

_CONTRACT_PACKAGE_RULES = """\
- award letter (خطاب الترسية): reference_no = its outgoing number (صادر);
  issue_date = the letter's date; contract_no = the tender / contract number
  it awards (رقم المنافسة, e.g. RFQ24/117); contract_value_with_vat = the
  awarded amount as printed (digits only, e.g. 8050000.00) when the letter
  says it includes VAT (شامل ضريبة القيمة المضافة), else ""; term_months =
  the execution period in months when the letter states one (مدة تنفيذ
  المشروع (18) شهر = "18").
- work commencement (محضر بدء الأعمال): commencement_date = the day the
  works are declared to have STARTED (تم البدء بالأعمال يوم ... الموافق
  2025/1/1) — the date the contract's term runs from; issue_date = the
  minutes' signing date; award_letter_no = رقم بيان / رقم خطاب الترسية it
  cites; contract_no = the project / contract number (رقم المشروع, RFQ...);
  contract_value_with_vat = المبلغ as printed when marked شامل الضريبة."""

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _digits(value: str) -> str:
    return re.sub(r"\D", "", (value or "").translate(_AR_DIGITS))


# Two establishment numbers, both 10 digits. The LEGACY commercial
# registration number is region-coded (1010… Riyadh, 2050… Dammam, 4030…
# Jeddah). The UNIFIED NATIONAL NUMBER (الرقم الوطني الموحد, issued by the
# National Information Center) always starts with 7 — and since the
# Commercial Register Law of 3 April 2025 it IS the registration number:
# the new one-page certificate prints nothing else, while legacy numbers
# are being retired through a grace period to 2030. A zakat certificate
# prints both, side by side. So the two are told apart by FORMAT, never by
# the label the reader saw.


def cr_number_ok(value: str) -> bool:
    d = _digits(value)
    return len(d) == 10 and not d.startswith("7")


def unified_number_ok(value: str) -> bool:
    d = _digits(value)
    return len(d) == 10 and d.startswith("7")


def plausible_identity_fields(fields: dict[str, str], *, file_name: str = "") -> dict[str, str]:
    """File each establishment number by its format, then drop what cannot
    be the identifier it was filed under. A schema-wide read fills every
    slot it can: on an award letter that prints no CR at all it returned the
    postal code (11437) as cr_number, and on a 2025-format CR certificate it
    files the unified number (7003145926) as the CR — either way the
    identity cross-check then accused the vendor of being "a different
    establishment". A CR number is 10 region-coded digits, a unified number
    10 digits starting with 7, a ZATCA VAT number 15 starting and ending in
    3; a value of another shape is another number. A falsely attributed
    identifier is worse than a missing one."""
    from app.services.validators import zatca_qr

    out = dict(fields)
    cr, uni = out.pop("cr_number", ""), out.pop("unified_number", "")
    for value, origin in ((cr, "cr_number"), (uni, "unified_number")):
        if not value:
            continue
        slot = "unified_number" if unified_number_ok(value) else "cr_number" if cr_number_ok(value) else origin
        if slot != origin:
            logger.info("attachment read: %s %r on %s filed as %s", origin, value, file_name, slot)
        out.setdefault(slot, value)
    for key, ok, shape in (
        ("cr_number", cr_number_ok, "region-coded 10-digit CR number"),
        ("unified_number", unified_number_ok, "10-digit unified national number starting with 7"),
        ("vat_number", lambda v: zatca_qr.vat_number_ok(_digits(v)), "15-digit VAT number"),
    ):
        value = out.get(key)
        if value and not ok(value):
            logger.info("attachment read: dropped %s %r on %s — not a %s", key, value, file_name, shape)
            del out[key]
    return out

def refile_detection(det: DetectedAttachment) -> DetectedAttachment:
    """A stored detection, its establishment numbers filed by format as a
    fresh read's would be. Detections live on the claim from the upload on
    and every later run reuses them — so a claim whose vendor file was
    identified before the format filing (2026-09-04) still carried its
    2025-format CR number (7…) as `cr_number`, and the format rule flagged a
    perfectly good certificate on every re-run. Witness statuses follow
    their values into the new slot; a dropped value loses its status."""
    fields = plausible_identity_fields(det.fields, file_name=det.file_name)
    if fields == det.fields:
        return det
    witness: dict[str, str] = {}
    for key, status in det.witness.items():
        value = det.fields.get(key)
        slot = key if fields.get(key) == value else next((k for k, v in fields.items() if v == value and k not in det.witness), "")
        if slot and fields.get(slot):
            witness[slot] = status
    return det.model_copy(update={"fields": fields, "witness": witness})


def refile_detections(dets: list[DetectedAttachment]) -> list[DetectedAttachment]:
    return [refile_detection(d) for d in dets]


# Formats are NOT stable: Saudi certificates are redesigned almost every
# year, and vendors file decades-old ones alongside current ones — so both
# prompts teach identification by issuer + content, never by layout.
_GUIDANCE = """Guidance — identify by ISSUER and CONTENT, never by layout or era: these
documents are redesigned almost every year, and vendors file decades-old
certificates, blurry scans, and photographed wall certificates. An obsolete
or unclear format is still the document it says it is.
- commercial registration = ANY Ministry of Commerce (وزارة التجارة) company
  or establishment registration certificate, whatever its title: السجل
  التجاري, شهادة السجل التجاري, شهادة تسجيل شركة مساهمة / شركة ذات مسؤولية
  محدودة / مؤسسة فردية, Company Registration Certificate. It carries a
  10-digit CR number (رقم السجل التجاري / رقم المنشأة).
  NOT a chamber of commerce (الغرفة التجارية) membership, a VAT registration,
  or a municipal licence — another certificate printing a CR number does not
  become the CR.
- Two establishment numbers, both 10 digits: the LEGACY CR number (رقم
  السجل التجاري, region-coded: 1010…, 2050…, 4030…) = cr_number, and the
  UNIFIED NATIONAL NUMBER (الرقم الوطني الموحد / الرقم الموحد للمنشأة / رقم
  هوية, always starting with 700) = unified_number. Since the 2025
  Commercial Register Law the CR certificate prints ONLY the unified number
  as the registration number — a 700… number goes in unified_number even
  when its label says السجل التجاري; a zakat certificate prints both.
  Neither is a postal code (الرمز البريدي, 5 digits), a P.O. box (ص.ب), a
  phone number, a tender / PO / RFQ number, an outgoing-letter number
  (صادر), a TIN (الرقم المميز) or a certificate number. Award letters and
  commencement minutes usually print none — leave both empty rather than
  fill them with another number.
  vat_number = ONLY the 15-digit الرقم الضريبي (starts with 3).
- العقد = contract; جدول الكميات = boq; خطاب الترسية / إشعار الترسية = award
  letter; محضر البدء بالأعمال / محضر تسليم الموقع = work commencement; شهادة
  الزكاة والدخل = zakat certificate; شهادة التأمينات الاجتماعية (GOSI) = gosi
  certificate."""

_SYSTEM = f"""\
You are identifying already-OCR'd Saudi vendor-file documents attached to a
payment claim. The input is MARKDOWN, one section per file, annotated like
[[FILE <name>]]. Treat the characters as GROUND TRUTH: never change, correct,
or re-guess any digit, date, name, or number. Organize only.

For EVERY file, decide which document it is and lift the identity fields it
prints. doc_key must be exactly one of:
{json.dumps(list(ATTACHMENT_TYPES), ensure_ascii=False)}
or "other" if none applies.

{_GUIDANCE}

OUTPUT — return ONLY this JSON (no fences, no commentary), input-file order:
[{{"file_name": "", "doc_key": "", "fields": {_FIELDS_JSON}}}]

RULES
- A file that bundles SEVERAL certificates (zakat + CR + GOSI + ...) appears
  once PER document found — same file_name repeated, one entry each.
- fields: only what THAT document PRINTS; use "" for anything absent.
- reference_no = the document's own number (award letter no., certificate
  no., minutes no. ...). Dates as printed (YYYY-MM-DD if derivable).
{_CONTRACT_PACKAGE_RULES}
- Every input file must appear at least once; a file matching nothing
  appears once with doc_key "other".
"""


def heuristic_doc_key(file_name: str) -> str:
    """Filename-based fallback classification — deterministic, never fails."""
    name = file_name.lower()
    # Vendors most often name the CR by its bare initialism — "CR Safari
    # 1010034600.pdf", "Att 1_ILF - CR - Valid until 08.06.2025.pdf" — and
    # their trade descriptor ("... Contracting ...") collides with the
    # contract hint, so the whole-token CR is judged first. A token, not a
    # substring: "crystal" or "concrete" must never trip it.
    if re.search(r"(?<![a-z0-9])c\.?r(?![a-z0-9])", name):
        return "commercial registration"
    for key, (_, _, hints) in ATTACHMENT_TYPES.items():
        if any(h in name for h in hints):
            return key
    return "other"


def _parse_json_list(text: str) -> list[dict]:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("no JSON array in model output")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, list):
        raise ValueError("model output is not a list")
    return data


def _fallback(file_names: list[str]) -> list[DetectedAttachment]:
    return [DetectedAttachment(file_name=n, doc_key=heuristic_doc_key(n)) for n in file_names]


# Every field a rule compares against another document, by the kind of
# witness its digits take. Anything read from a page and NOT in one of these
# three lists (a vendor name, a Hijri date) is shown on the card but never
# settled or graded by its witness.
WITNESS_IDENTIFIERS = ("cr_number", "unified_number", "vat_number", "reference_no", "award_letter_no", "contract_no")
WITNESS_AMOUNTS = ("contract_value_with_vat",)
WITNESS_DATES = ("commencement_date", "issue_date", "expiry_date")
WITNESSED_FIELDS = WITNESS_IDENTIFIERS + WITNESS_AMOUNTS + WITNESS_DATES

# Per-field witness status recorded on the detection, read by the rules:
#   printed     — the value, as read, is in the page's text (text layer or OCR)
#   corrected   — the read was one slip from the ONE printed token; the token won
#   unconfirmed — no page text, or the read is neither printed nor near one thing
WITNESS_PRINTED, WITNESS_CORRECTED, WITNESS_UNCONFIRMED = "printed", "corrected", "unconfirmed"


def witness_fields(fields: dict[str, str], raw_text: str) -> tuple[dict[str, str], dict[str, str]]:
    """The invoice reader's text-layer witness, applied to every field a rule
    will compare: a born-digital document carries its digits EXACTLY in the
    PDF text layer (a scan: in a deterministic OCR of its page), while the
    vision read can transpose or drop one — or, in a 15-digit VAT number,
    two. When a read value is absent from the text and exactly ONE printed
    token sits a slip away, the printed token replaces the read — silently:
    the reader getting the digits right, not a finding (see text_layer.py).
    A value is only ever corrected toward what ITS OWN page prints, never
    toward another document or the header — a genuine typo on a letter
    survives here and is the cross-check's to flag. Returns the settled
    fields and a status per witnessed field (see WITNESS_*); with no usable
    text every witnessed field is `unconfirmed`, and the rules grade a
    one-digit disagreement on an unconfirmed value as a question for the
    reviewer, not as an accusation."""
    from app.services.extraction import text_layer as tl

    out = dict(fields)
    present = [k for k in WITNESSED_FIELDS if out.get(k)]
    if not raw_text or not tl.usable(raw_text):
        return out, {k: WITNESS_UNCONFIRMED for k in present}
    norm = tl.normalize(raw_text)
    status: dict[str, str] = {}
    for key in present:
        value = out[key]
        if key in WITNESS_IDENTIFIERS:
            if tl.contains_identifier(norm, value):
                status[key] = WITNESS_PRINTED
                continue
            alt = tl.near_identifier(norm, value)
        elif key in WITNESS_AMOUNTS:
            v = _amount(value)
            if v <= 0:
                status[key] = WITNESS_UNCONFIRMED
                continue
            if tl.contains_amount(norm, v):
                status[key] = WITNESS_PRINTED
                continue
            cands = tl.near_amounts(norm, v)
            alt = f"{cands[0]:.2f}" if len(cands) == 1 else None
        else:
            alt, printed = _witness_date(raw_text, value)
            if printed:
                status[key] = WITNESS_PRINTED
                continue
        if alt:
            logger.info("attachment witness: %s %r -> %r (page text)", key, value, alt)
            out[key] = alt
            status[key] = WITNESS_CORRECTED
        else:
            status[key] = WITNESS_UNCONFIRMED
    return out, status


def witness_identity_fields(fields: dict[str, str], raw_text: str) -> dict[str, str]:
    """The settled fields alone (see witness_fields)."""
    return witness_fields(fields, raw_text)[0]


def _amount(value: str) -> float:
    try:
        return float((value or "").translate(_AR_DIGITS).replace(",", "").replace(" ", "") or 0)
    except ValueError:
        return 0.0


_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _witness_date(raw_text: str, value: str) -> tuple[str | None, bool]:
    """(correction, printed) for one Gregorian date the reader returned, in
    ISO or as printed. Printed = the page carries a date with that year and
    that day/month pair in EITHER order (digits are witnessed here, the
    print's day/month convention is settled elsewhere). Otherwise the ONE
    printed Gregorian date whose eight digits are a single slip from the
    read's is the correction — a year misread, a swapped pair of digits.
    Nothing near or several near (an issue date is often one digit from the
    expiry): unconfirmed. Hijri prints (year < 1900) are never touched."""
    from app.services.extraction import text_layer as tl
    from app.services.extraction.dates import as_date

    d = as_date(value)
    if d is None or d.year < 1900:
        return None, False
    printed = [p for p in tl.printed_dates(raw_text) if 1900 <= p.y <= 2200]
    for p in printed:
        if p.y == d.year and {p.a, p.b} == {d.day, d.month}:
            return None, True
    read = f"{d.year:04d}{d.month:02d}{d.day:02d}"
    cands: set[str] = set()
    for p in printed:
        for mo, day in ((p.a, p.b), (p.b, p.a)) if not p.iso else ((p.a, p.b),):
            iso = tl._iso(p.y, mo, day)
            if iso and tl.near(iso.replace("-", ""), read):
                cands.add(iso)
    return (cands.pop() if len(cands) == 1 else None), False



_VISION_SYSTEM = f"""\
You are identifying the Saudi vendor-file document(s) inside ONE uploaded
attachment, reading its pages visually. Vendors often scan SEVERAL
certificates into a single bundle PDF — find them all. Never change, correct, or re-guess any
digit, date, name, or number — report what is printed, Arabic-Indic digits
٠١٢٣٤٥٦٧٨٩ read one by one.

Decide which document it is. doc_key must be exactly one of:
{json.dumps(list(ATTACHMENT_TYPES), ensure_ascii=False)}
or "other" if none applies.

{_GUIDANCE}

OUTPUT — return ONLY this JSON (no fences, no commentary):
{{"documents": [{{"doc_key": "", "page": 1, "fields": {_FIELDS_JSON}}}]}}

RULES
- ONE entry PER DOCUMENT found: a bundle scan (zakat + CR + GOSI + ...) gets
  one entry for each, each with its own page and fields. A single-document
  file gets exactly one entry.
- Pages whose document matches NO listed doc_key (IBAN letter, chamber of
  commerce membership, saudization certificate ...) get no entry — but if
  NOTHING in the file matches, return one {{"doc_key": "other"}} entry.
- fields: only what THAT document PRINTS; use "" for anything absent.
- reference_no = the document's own number (award letter no., certificate
  no., minutes no. ...). Dates as printed (YYYY-MM-DD if derivable).
{_CONTRACT_PACKAGE_RULES}
- page = the 1-based page (within the pages given) where that document's
  identity fields / title are printed.
"""


def entries_from_raw(raw: Any, file_name: str) -> list[DetectedAttachment]:
    """Model output -> detections. Accepts the documents-array shape and the
    legacy single-object shape. Only known doc_keys survive, one entry per
    key (the first — lowest page — wins): a bundle yields several detections,
    a single certificate yields one, junk yields none."""
    docs = raw.get("documents") if isinstance(raw, dict) else None
    if not isinstance(docs, list):
        docs = [raw] if isinstance(raw, dict) else []
    out: list[DetectedAttachment] = []
    seen: set[str] = set()
    for d in docs:
        if not isinstance(d, dict):
            continue
        key = str(d.get("doc_key") or "")
        if key not in ATTACHMENT_TYPES or key in seen:
            continue
        fields = plausible_identity_fields(
            {k: str(v) for k, v in (d.get("fields") or {}).items() if k in FIELD_KEYS and v}, file_name=file_name
        )
        try:
            page = int(d.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        out.append(DetectedAttachment(file_name=file_name, doc_key=key, fields=fields, page=max(page, 0)))
        seen.add(key)
    return out


def _scan_witness(path: Path, page: int, last_page: int, fields: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """A scan has no text layer to witness its values, and a second model
    read is no witness either — measured on a Ministry of Commerce
    certificate, a focused re-read turned a CORRECT ١٠١٠٢٠٤٦٣١ into
    1010724631 (the same ٢/٧ blind spot on thin Arabic-Indic digits); and on
    a scanned award letter the schema read transposed 25218643 into 25128643
    with nothing to check it against (2026-09-08, a genuine claim rejected).
    So a scan gets a deterministic OCR of its cited page (Azure CU, cached
    with the evidence locate's layout — the same page the reviewer's
    highlight will need, so in steady state the OCR is free) as the text to
    witness every compared field against; a neighbour page joins only while
    a value is still unconfirmed — the schema read's page attribution slips
    by one on a multi-page certificate (QR card, certificate, branches
    list). OCR unavailable: nothing is changed, every field stays
    `unconfirmed`, and the rules know it."""
    from app.services.extraction.locate import page_text

    if not any(fields.get(k) for k in WITNESSED_FIELDS):
        return fields, {}
    texts: list[str] = []
    out, status = witness_fields(fields, "")
    for p in (page, page - 1, page + 1):
        if not 1 <= p <= last_page:
            continue
        try:
            texts.append(page_text(path, p))
        except Exception:
            logger.warning("scan witness: OCR unavailable for %s p.%d", path.name, p, exc_info=True)
            continue
        out, status = witness_fields(fields, "\n".join(texts))
        if WITNESS_UNCONFIRMED not in status.values():
            break
    return out, status


def _identify_vision(path: Path, client: Any) -> list[DetectedAttachment]:
    """GPT vision read of ONE upload (first pages only), cached by content.
    Returns every document identified in the file — one for a plain
    certificate, several for a bundle scan. Identifiers get the invoice
    reader's treatment: a born-digital file's text layer rides along as a
    hint (exact digits to copy) and witnesses the result; a scan is
    witnessed against a deterministic OCR of its cited page instead."""
    from app.services.extraction import text_layer
    from app.services.extraction.gpt_vision import build_units, call_json, unit_blocks, vision_model

    s = get_settings()
    data = path.read_bytes()
    stamp = (
        f"{_VISION_SYSTEM}\x00ocr-witness\x00{vision_model()}\x00{s.gpt_vision_attachment_max_pages}"
        f"\x00img{s.gpt_vision_render_dpi}\x00w5"
    )
    cache = _CACHE_DIR / f"{hashlib.sha256(data + stamp.encode('utf-8')).hexdigest()}.json"
    if s.extraction_cache and cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            return [DetectedAttachment.model_validate(e) for e in (cached if isinstance(cached, list) else [cached])]
        except Exception:
            pass
    units = build_units(path, "attachment", chunk_pages=max(1, s.gpt_vision_attachment_max_pages), max_pages=s.gpt_vision_attachment_max_pages)
    unit = units[0]  # identity documents & bundles: the first pages carry everything
    text = ""
    try:
        text = text_layer.unit_text(unit)
    except Exception:
        logger.debug("text layer unavailable for %s", path.name, exc_info=True)
    hinted = bool(text) and text_layer.usable(text)
    content: list[dict[str, Any]] = [*unit_blocks(unit)]
    if hinted:
        content.append({"type": "input_text", "text": text_layer.hint_block(text)})
    content.append({"type": "input_text", "text": f"File: {path.name}\nReturn ONLY the JSON object."})
    raw = call_json(client, system=_VISION_SYSTEM, content=content, model=vision_model(), effort=s.gpt_vision_effort, max_tokens=4000)
    dets = entries_from_raw(raw, path.name)
    if not dets:
        # An unclear scan or an obsolete template often reads as "other" at
        # low effort. One second look, thinking harder, before conceding.
        try:
            retry = call_json(client, system=_VISION_SYSTEM, content=content, model=vision_model(), effort="high", max_tokens=4000)
            dets = entries_from_raw(retry, path.name)
        except Exception:
            logger.debug("high-effort second look failed for %s", path.name, exc_info=True)
    if not dets:  # still unknown — let the filename try
        dets = [DetectedAttachment(file_name=path.name, doc_key=heuristic_doc_key(path.name))]
    for det in dets:
        if hinted:
            det.fields, det.witness = witness_fields(det.fields, text)
        elif det.page:
            det.fields, det.witness = _scan_witness(path, det.page, unit.page_count, det.fields)
        else:
            det.witness = witness_fields(det.fields, "")[1]
    if s.extraction_cache:
        try:
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps([d.model_dump() for d in dets], ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return dets


def classify_attachments_vision(paths: list[Path], display_names: list[str] | None = None) -> list[DetectedAttachment]:
    """`gpt` engine: identify every upload with one parallel vision read each.
    A file whose read fails still comes back, classified by its filename."""
    from app.services.extraction.gpt_vision import make_client

    names = display_names or [p.name for p in paths]
    if not paths:
        return []
    try:
        client = make_client()
    except Exception:
        logger.exception("GPT reader not configured — falling back to filename heuristics")
        return _fallback(names)

    def _one(item: tuple[Path, str]) -> list[DetectedAttachment]:
        path, name = item
        try:
            dets = _identify_vision(path, client)
            for det in dets:
                det.file_name = name
            return dets
        except Exception:
            logger.exception("attachment identification failed for %s — filename heuristic", name)
            return [DetectedAttachment(file_name=name, doc_key=heuristic_doc_key(name))]

    s = get_settings()
    with ThreadPoolExecutor(max_workers=max(1, min(s.gpt_vision_concurrency, len(paths)))) as pool:
        return [det for dets in pool.map(_one, list(zip(paths, names))) for det in dets]


def classify_attachments(markdown_by_file: list[tuple[str, str]]) -> list[DetectedAttachment]:
    """markdown_by_file: (file_name, markdown) per OCR'd upload. Files whose
    OCR failed should be passed with markdown '' — they still get a heuristic
    classification so the reviewer sees every upload accounted for."""
    names = [n for n, _ in markdown_by_file]
    readable = [(n, md) for n, md in markdown_by_file if md]
    if not readable:
        return _fallback(names)

    from app.services.extraction.gpt_vision import no_prompt_cache

    s = get_settings()
    client = OpenAI(api_key=s.azure_openai_api_key, base_url=s.azure_openai_base_url, timeout=s.gpt_judge_timeout_seconds, max_retries=1)
    corpus = "\n\n".join(f"[[FILE {n}]]\n{md}" for n, md in readable)
    try:
        response = client.chat.completions.create(
            model=s.azure_openai_model,
            messages=[{"role": "system", "content": _SYSTEM}, {"role": "user", "content": corpus}],
            **no_prompt_cache(s.azure_openai_model),
        )
        known: dict[str, dict[str, DetectedAttachment]] = {}  # name -> doc_key -> det
        other: dict[str, DetectedAttachment] = {}
        for entry in _parse_json_list(response.choices[0].message.content or ""):
            fields = {k: str(v) for k, v in (entry.get("fields") or {}).items() if k in FIELD_KEYS and v}
            key = entry.get("doc_key", "other")
            name = str(entry.get("file_name", ""))
            fields = plausible_identity_fields(fields, file_name=name)
            if key not in ATTACHMENT_TYPES:
                key = heuristic_doc_key(name)  # model said "other"/unknown — let the filename try
            det = DetectedAttachment(file_name=name, doc_key=key, fields=fields)
            if key in ATTACHMENT_TYPES:
                known.setdefault(name, {}).setdefault(key, det)  # a bundle: several entries per file
            else:
                other.setdefault(name, det)
        # Every upload comes back classified, GPT-first, heuristic otherwise;
        # a bundle file contributes one detection per document found in it.
        out: list[DetectedAttachment] = []
        for n in names:
            dets = list(known.get(n, {}).values())
            out.extend(dets or [other.get(n) or DetectedAttachment(file_name=n, doc_key=heuristic_doc_key(n))])
        return out
    except Exception:
        logger.exception("attachment classification failed — falling back to filename heuristics")
        return _fallback(names)
