/**
 * Finding a value in a page's text — the viewer's half of the matcher the
 * backend runs on OCR words (extraction/locate.py) and on the PDF text layer
 * (extraction/text_layer.py). The three agree on one normalisation
 * (extraction/textnorm.py) so a value the reader witnessed is a value the
 * viewer can highlight:
 *
 *   • Arabic-Indic / Persian digits → ASCII, the Arabic decimal mark → ".";
 *   • invisible format characters dropped (bidi marks, zero-width joiners,
 *     the BOM — born-digital Arabic PDFs wrap dates and numbers in them);
 *   • presentation forms folded (NFKC), tatweel / harakat dropped, Perso-
 *     Arabic letter variants unified (kaf, yeh, hamza'd alef);
 *   • thousands separators dropped ("63,333.33" → "63333.33"; a decimal
 *     comma "2,50" stays); whitespace dropped, remembered as a word break.
 *
 * And they match the same way: the page's text items are flattened into ONE
 * string with no separator — pdf.js splits "18-06-2026" into the items
 * "18", "-", "06", "-", "2026", and CU splits a sentence into words — so a
 * value that spans items still matches as one run, and a number must be the
 * whole printed number (never "2025" inside "01/01/2025").
 *
 * Pure TypeScript, no DOM: the reader wraps the spans this returns.
 */

// ── normalisation ────────────────────────────────────────────────────────────

const AR_DIGITS: Record<string, string> = {
  "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
  "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
  "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
  "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
  "٫": ".", "٬": ",",
}

// NFKC does not unify these — they are distinct letters, not presentation
// forms: Persian kaf / yeh, hamza'd alefs, the heh variants OCR emits for a
// final heh ("شہر"). Yeh-maqsura (ى) is deliberately NOT folded: it changes
// real words. Mirrors extraction/textnorm.py.
const AR_LETTERS: Record<string, string> = {
  "ک": "ك", "ی": "ي", "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
  "ہ": "ه", "ۀ": "ه", "ە": "ه",
}

export function foldChar(c: string | undefined): string {
  return c == null ? "" : (AR_DIGITS[c] ?? c)
}

export function isDigit(c: string): boolean {
  return c >= "0" && c <= "9"
}

// Bidi controls (U+200B–U+200F, U+202A–U+202E, U+2066–U+2069), the word
// joiner block (U+2060–U+2064), the BOM and the Arabic letter mark (U+061C).
function isFormatChar(c: string): boolean {
  const cp = c.codePointAt(0) ?? 0
  return (
    (cp >= 0x200b && cp <= 0x200f) ||
    (cp >= 0x202a && cp <= 0x202e) ||
    (cp >= 0x2060 && cp <= 0x2064) ||
    (cp >= 0x2066 && cp <= 0x2069) ||
    cp === 0xfeff ||
    cp === 0x061c
  )
}

// Tatweel/kashida (U+0640) + harakat (U+064B–U+0652) + superscript alef (U+0670).
function isArabicMark(c: string): boolean {
  const cp = c.codePointAt(0) ?? 0
  return cp === 0x0640 || (cp >= 0x064b && cp <= 0x0652) || cp === 0x0670
}

function isSpace(c: string): boolean {
  return /\s/.test(c)
}

// A thousands separator is a comma / space / Arabic separator between a digit
// and EXACTLY three digits ("63,333.33" → "63333.33"); a decimal comma
// ("2,50") stays, so the printed 2,50% matches the 2.50% candidate.
function isThousandsSep(s: string, i: number): boolean {
  const c = s[i]
  if (c !== "," && c !== " " && c !== "٬" && c !== " " && c !== " ") return false
  if (!isDigit(foldChar(s[i - 1]))) return false
  for (let k = 1; k <= 3; k++) if (!isDigit(foldChar(s[i + k]))) return false
  return !isDigit(foldChar(s[i + 4]))
}

/** One page's text, flattened: `norm[k]` is a normalised character,
 *  `owner[k]` the index of the text item it came from, `pos[k]` its index
 *  in that item's original string, `brk[k]` whether a word break (whitespace
 *  or an item boundary) precedes it. */
export interface Flat {
  norm: string
  owner: number[]
  pos: number[]
  brk: boolean[]
}

export interface TextItem {
  index: number
  str: string
}

export function flattenItems(items: TextItem[]): Flat {
  let norm = ""
  const owner: number[] = []
  const pos: number[] = []
  const brk: boolean[] = []
  for (const it of items) {
    let pendingBreak = true
    const s = it.str
    for (let i = 0; i < s.length; i++) {
      const c = s[i] as string
      if (isFormatChar(c) || isThousandsSep(s, i)) continue
      if (isSpace(c)) {
        pendingBreak = true
        continue
      }
      for (const ch of foldChar(c).normalize("NFKC")) {
        if (isArabicMark(ch)) continue
        norm += (AR_LETTERS[ch] ?? ch).toLowerCase()
        owner.push(it.index)
        pos.push(i)
        brk.push(pendingBreak)
        pendingBreak = false
      }
    }
  }
  return { norm, owner, pos, brk }
}

/** The matching form of a value (whitespace dropped, like the page). */
export function normalize(s: string): string {
  return flattenItems([{ index: 0, str: s }]).norm
}

// ── dates ────────────────────────────────────────────────────────────────────

const EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
// Gulf press convention first (what Saudi documents print), the Levantine
// names after it — a contractor's letter may use either.
const AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
const AR_MONTHS_LEVANT = ["كانون الثاني", "شباط", "آذار", "نيسان", "أيار", "حزيران", "تموز", "آب", "أيلول", "تشرين الأول", "تشرين الثاني", "كانون الأول"]

function ordinal(d: number): string {
  const v = d % 100
  return v >= 11 && v <= 13 ? "th" : (["th", "st", "nd", "rd"][d % 10] ?? "th")
}

/** An ISO "YYYY-MM-DD" or a day-first "DD/MM/YYYY" (any digit script) as
 *  {y, m, d}; null for anything else — a duration, prose, an amount. */
export function parseDate(value: string): { y: number; m: number; d: number } | null {
  const s = [...value.trim()].map((c) => (isFormatChar(c) ? "" : foldChar(c))).join("")
  let mt = s.match(/^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/)
  let p: { y: number; m: number; d: number } | null = null
  if (mt) p = { y: +mt[1]!, m: +mt[2]!, d: +mt[3]! }
  else {
    mt = s.match(/^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$/)
    if (mt) p = { y: +mt[3]!, m: +mt[2]!, d: +mt[1]! }
  }
  if (!p || p.m < 1 || p.m > 12 || p.d < 1 || p.d > 31 || p.y < 1000) return null
  return p
}

/** Every way a page prints a date, most likely first: the Saudi day-first
 *  numerics, year-first, then the month-first the D365 report prints, padded
 *  before unpadded; then month names in English and Arabic. Mirrors
 *  extraction/dates.py minus the Hijri forms — those need the Umm al-Qura
 *  tables, so the server's OCR locate covers a Hijri-only page. No
 *  space-separated numerics: "1 1 2025" normalises to the amount 112,025. */
export function dateVariants(value: string): string[] {
  const p = parseDate(value)
  if (!p) return []
  const { y, m, d } = p
  const out: string[] = []
  for (const padded of [true, false]) {
    const dd = padded ? String(d).padStart(2, "0") : String(d)
    const mm = padded ? String(m).padStart(2, "0") : String(m)
    for (const parts of [[dd, mm, y], [y, mm, dd], [mm, dd, y]]) {
      for (const s of ["/", "-", "."]) out.push(parts.join(s))
    }
  }
  const dd = String(d).padStart(2, "0")
  const en = EN_MONTHS[m - 1]!
  out.push(`${d} ${en} ${y}`, `${dd} ${en} ${y}`, `${en} ${d}, ${y}`, `${en} ${d} ${y}`, `${d}${ordinal(d)} ${en} ${y}`)
  out.push(`${d} ${en.slice(0, 3)} ${y}`, `${en.slice(0, 3)} ${d}, ${y}`)
  for (const ar of [AR_MONTHS[m - 1]!, AR_MONTHS_LEVANT[m - 1]!]) out.push(`${d} ${ar} ${y}`, `${dd} ${ar} ${y}`)
  return out
}

// ── candidates ───────────────────────────────────────────────────────────────

/** Candidate printed forms of ONE value: itself, its date renderings, the
 *  2-decimal money rendering of a number ("55000" also tries "55000.00"),
 *  the decimal-comma form ("2.50" printed "2,50"), and — for a long text
 *  such as a verbatim clause — its first words, so a clause the page prints
 *  with a different line break or a slip further on still highlights where
 *  it starts. Raw strings; the matcher normalises them. */
export function rawCandidates(raw: string): string[] {
  const v = (raw ?? "").trim()
  if (!v) return []
  const out = [v, ...dateVariants(v)]
  const n = Number(v.replace(/,/g, ""))
  if (Number.isFinite(n) && /^[\d.,]+$/.test(v)) out.push(n.toFixed(2), String(n))
  if (!parseDate(v)) {
    // Not for a 3-digit fraction, which would read as a thousand.
    for (const c of [...out]) {
      if (/\d\.\d/.test(c) && !/\d\.\d{3}(?!\d)/.test(c)) out.push(c.replace(/(\d)\.(?=\d)/g, "$1,"))
    }
  }
  const words = v.split(/\s+/).filter(Boolean)
  if (words.length >= 4) {
    const lead = words.slice(0, 3).join(" ")
    if (lead.replace(/\s+/g, "").length >= 6) out.push(lead)
  }
  return out
}

// Boolean / derived values are never literal page text — don't highlight them.
const NON_LITERAL = new Set(["yes", "no", "true", "false", "n/a", "na", "none", "unknown", "null"])

export function buildRawList(value?: string, also?: string[]): string[] {
  const v = (value ?? "").trim().toLowerCase()
  const items = NON_LITERAL.has(v) ? [] : rawCandidates(value ?? "")
  for (const term of also ?? []) items.push(...rawCandidates(term))
  return Array.from(new Set(items.filter(Boolean)))
}

/** Normalised, de-duplicated needles of a raw list, order kept. */
export function needles(raw: string[]): string[] {
  return Array.from(new Set(raw.map(normalize).filter(Boolean)))
}

// ── matching ─────────────────────────────────────────────────────────────────

const NUMERIC = /^[\d.,:/%\-()]+$/

function isAlnum(c: string | undefined): boolean {
  return c != null && /[\p{L}\p{N}]/u.test(c)
}

// A short value must sit on a word boundary ("no" is not inside "none").
function onBoundary(f: Flat, idx: number, end: number): boolean {
  const left = idx === 0 || f.brk[idx] === true || !isAlnum(f.norm[idx - 1])
  const right = end >= f.norm.length || f.brk[end] === true || !isAlnum(f.norm[end])
  return left && right
}

// A number must be the WHOLE printed number: "89.9" is not inside "189.9" or
// "89.95", item "2.14" is not inside clause "3.2.14" or "2.14.1", "2025" is
// not inside the date "01/01/2025" (a separator + digit on either side
// continues the number). Only the same word counts — a break ends the run.
function onDigitBoundary(f: Flat, idx: number, end: number): boolean {
  const n = f.norm
  if (idx > 0 && !f.brk[idx]) {
    if (isDigit(n[idx - 1]!)) return false
    if ("./-".includes(n[idx - 1]!) && idx > 1 && !f.brk[idx - 1] && isDigit(n[idx - 2]!)) return false
  }
  if (end < n.length && !f.brk[end]) {
    if (isDigit(n[end]!)) return false
    if ("./-".includes(n[end]!) && end + 1 < n.length && !f.brk[end + 1] && isDigit(n[end + 1]!)) return false
  }
  return true
}

export interface Hit {
  idx: number
  end: number
}

/** Every occurrence of a normalised needle in the flattened page. */
export function findAll(f: Flat, needle: string): Hit[] {
  if (!needle) return []
  const short = needle.length < 4
  const numeric = NUMERIC.test(needle) && /\d/.test(needle)
  const out: Hit[] = []
  let start = 0
  for (;;) {
    const idx = f.norm.indexOf(needle, start)
    if (idx === -1) return out
    const end = idx + needle.length
    if ((!short || onBoundary(f, idx, end)) && (!numeric || onDigitBoundary(f, idx, end))) out.push({ idx, end })
    start = idx + 1
  }
}

/** A slice of one text item's ORIGINAL string to mark. */
export interface Span {
  start: number
  end: number
  primary: boolean
}

function addSpans(f: Flat, hits: Hit[], primary: boolean, into: Map<number, Span[]>): void {
  const push = (item: number, start: number, end: number) => {
    const list = into.get(item) ?? []
    list.push({ start, end, primary })
    into.set(item, list)
  }
  for (const h of hits) {
    let cur = -1
    let s = 0
    let e = 0
    for (let k = h.idx; k < h.end; k++) {
      const o = f.owner[k]!
      const p = f.pos[k]!
      if (o !== cur) {
        if (cur !== -1) push(cur, s, e)
        cur = o
        s = p
        e = p + 1
      } else {
        s = Math.min(s, p)
        e = Math.max(e, p + 1)
      }
    }
    if (cur !== -1) push(cur, s, e)
  }
}

export interface PageMatch {
  /** item index → slices to mark, in no particular order */
  spans: Map<number, Span[]>
  /** the value itself (a primary needle) is on the page */
  found: boolean
}

/** Mark the page: the first primary needle that occurs wins (every
 *  occurrence marked strongly — the forms are tried most-likely first, like
 *  the server's ladder); the row context is marked faintly wherever it is. */
export function matchPage(items: TextItem[], primary: string[], also: string[] = []): PageMatch {
  const f = flattenItems(items)
  const spans = new Map<number, Span[]>()
  let found = false
  for (const needle of primary) {
    const hits = findAll(f, needle)
    if (hits.length) {
      found = true
      addSpans(f, hits, true, spans)
      break
    }
  }
  for (const needle of also) {
    const hits = findAll(f, needle)
    if (hits.length) addSpans(f, hits, false, spans)
  }
  return { spans, found }
}

/** The non-overlapping slices to wrap in one item, primary ones first. */
export function orderedSpans(spans: Span[] | undefined): Span[] {
  if (!spans?.length) return []
  const sorted = [...spans].sort((a, b) => Number(b.primary) - Number(a.primary) || a.start - b.start)
  const out: Span[] = []
  for (const sp of sorted) {
    if (out.some((o) => sp.start < o.end && o.start < sp.end)) continue
    out.push(sp)
  }
  return out.sort((a, b) => a.start - b.start)
}
