import * as React from "react"
import { Document, Page, pdfjs } from "react-pdf"
import {
  ChevronLeft,
  ChevronRight,
  Download,
  FileText,
  Loader2,
  Minus,
  Plus,
  X,
} from "lucide-react"
import "react-pdf/dist/Page/TextLayer.css"
import "react-pdf/dist/Page/AnnotationLayer.css"

import { useLang } from "@/lib/i18n"
import { claimFileUrl, locateInDocument, type LocatePoint } from "@/lib/api"
import { buildRawList, matchPage, needles, orderedSpans, type PageMatch, type TextItem } from "@/lib/textmatch"
import { usePdfViewer, type PdfViewRequest } from "@/components/PdfViewerContext"

/**
 * Embedded document reader with value highlighting, ported from the
 * prequalification agent's PdfViewerPanel, INCLUDING the Azure-CU polygon
 * fallback: when the text layer can't be matched — scanned contracts,
 * rotated BoQ tables — the server OCR-locates the value and the viewer draws
 * its word polygons over the rendered page.
 *
 * The text-layer match runs on the WHOLE page flattened (lib/textmatch.ts —
 * the same normalisation and boundary rules the server applies to OCR
 * words): pdf.js splits a printed "18-06-2026" into five items, and a value
 * that spans items must still be found and marked across them.
 */

// pdf.js parses/renders off the main thread; Vite bundles the shipped worker.
pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url
).toString()

function escapeHtml(s: string): string {
  return s.replace(
    /[&<>"]/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c] as string
  )
}

// Docked in the Shell's flex row (see App.tsx): takes real width so the page
// reflows beside it, and sticks to the viewport while the page scrolls.
const PANEL_CLASS =
  "sticky top-0 z-30 flex h-svh w-[min(600px,45vw)] shrink-0 flex-col border-s border-border bg-card shadow-xl"

const IMAGE_EXTS = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "avif", "tif", "tiff"])

function fileKind(name: string | undefined): "pdf" | "image" | "other" {
  const ext = (name ?? "").split(".").pop()?.toLowerCase() ?? ""
  if (ext === "pdf") return "pdf"
  if (IMAGE_EXTS.has(ext)) return "image"
  return "other"
}

type PdfProxy = {
  numPages: number
  getPage: (n: number) => Promise<{ getTextContent: () => Promise<{ items: Array<{ str?: string }> }> }>
}

// The page's text items as the matcher wants them: index in pdf.js's full
// item list (react-pdf hands the renderer that index), text or "" for a
// marked-content item.
async function pageItems(pdf: PdfProxy, page: number): Promise<TextItem[]> {
  const tc = await (await pdf.getPage(page)).getTextContent()
  return tc.items.map((it, index) => ({ index, str: typeof it.str === "string" ? it.str : "" }))
}

// Scan every page's text for the value and return its 1-based page.
async function findCandidatePage(pdf: PdfProxy, candidates: string[], skipPage: number): Promise<number | null> {
  const terms = candidates.filter((c) => c.length >= 4)
  if (!terms.length) return null
  for (let i = 1; i <= pdf.numPages; i++) {
    if (i === skipPage) continue
    try {
      if (matchPage(await pageItems(pdf, i), terms).found) return i
    } catch {
      /* skip unreadable page */
    }
  }
  return null
}

export function PdfViewerPanel() {
  const { request, open } = usePdfViewer()
  if (!open || !request) return null
  // Remount per request so per-document state initialises fresh.
  return <DocViewer key={request.nonce} request={request} />
}

function DocViewer({ request }: { request: PdfViewRequest }) {
  switch (fileKind(request.fileName)) {
    case "pdf":
      return <PdfReader request={request} />
    case "image":
      return <ImageReader request={request} />
    default:
      return <FallbackReader request={request} />
  }
}

function ViewerHeader({ request, tools }: { request: PdfViewRequest; tools?: React.ReactNode }) {
  const { t } = useLang()
  const { close } = usePdfViewer()
  return (
    <div className="flex items-center gap-2 border-b border-border px-3 py-2">
      <FileText className="text-muted-foreground size-4 shrink-0" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium">{request.fileName ?? t("Document", "المستند")}</div>
        {request.fieldName && (
          <div className="text-muted-foreground truncate text-xs">{request.fieldName}</div>
        )}
      </div>
      {tools}
      <a
        href={claimFileUrl(request.claimId, request.index)}
        target="_blank"
        rel="noreferrer"
        className="hover:bg-secondary rounded p-1 transition"
        aria-label={t("Open in new tab", "فتح في علامة تبويب جديدة")}
      >
        <Download className="size-4" />
      </a>
      <button
        type="button"
        onClick={close}
        className="hover:bg-secondary rounded p-1 transition"
        aria-label={t("Close", "إغلاق")}
      >
        <X className="size-4" />
      </button>
    </div>
  )
}

function ZoomControls({ onOut, onIn }: { onOut: () => void; onIn: () => void }) {
  const { t } = useLang()
  return (
    <div className="flex items-center gap-1">
      <button type="button" onClick={onOut} className="hover:bg-secondary rounded p-1 transition" aria-label={t("Zoom out", "تصغير")}>
        <Minus className="size-4" />
      </button>
      <button type="button" onClick={onIn} className="hover:bg-secondary rounded p-1 transition" aria-label={t("Zoom in", "تكبير")}>
        <Plus className="size-4" />
      </button>
    </div>
  )
}

function PdfReader({ request }: { request: PdfViewRequest }) {
  const { t, dir } = useLang()
  const [numPages, setNumPages] = React.useState(0)
  const [pageNum, setPageNum] = React.useState(Math.max(request.page ?? 1, 1))
  const [zoom, setZoom] = React.useState(0.94)
  const [containerW, setContainerW] = React.useState(0)
  const [error, setError] = React.useState<string | null>(null)
  const scrollRef = React.useRef<HTMLDivElement>(null)
  const pdfRef = React.useRef<PdfProxy | null>(null)
  const docSearched = React.useRef(false)

  // Azure CU OCR fallback (polygons drawn over the page) for when the text
  // layer can't be matched — scanned pages or a corrupt Arabic text layer.
  const [cuPolys, setCuPolys] = React.useState<LocatePoint[][] | null>(null)
  const [cuLoading, setCuLoading] = React.useState(false)
  const [pageDims, setPageDims] = React.useState<{ w: number; h: number } | null>(null)
  // The page CU actually found the value on (may differ from the cited page);
  // the overlay only draws while that page is showing.
  const [cuPage, setCuPage] = React.useState<number | null>(null)
  const cuTried = React.useRef(false)

  // Fit-to-width: track the panel's usable width. The scroll container reserves
  // its scrollbar gutter so clientWidth stays constant (no resize feedback loop).
  React.useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const measure = () =>
      setContainerW((prev) => {
        const next = el.clientWidth - 24
        return Math.abs(next - prev) > 1 ? next : prev
      })
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const pageWidth = containerW > 0 ? Math.round(containerW * zoom) : undefined

  const url = claimFileUrl(request.claimId, request.index)
  const file = React.useMemo(() => ({ url }), [url])

  // THE value (the number the reviewer clicked) vs its row context (item
  // code, unit price). The value is what gets found, scrolled to and, on a
  // scanned page, OCR-located; the context is only marked alongside it and
  // never decides which page to show — an item code like "2.14" also occurs
  // as clause numbering on unrelated pages.
  const rawList = React.useMemo(() => buildRawList(request.highlight), [request.highlight])
  const alsoRawList = React.useMemo(() => buildRawList(undefined, request.highlightAlso), [request.highlightAlso])
  const anchorList = React.useMemo(
    () => (request.highlightExtra?.trim() ? [request.highlightExtra.trim()] : []),
    [request.highlightExtra]
  )
  const primaryCandidates = React.useMemo(() => needles(rawList), [rawList])
  const alsoCandidates = React.useMemo(
    () => needles(alsoRawList).filter((c) => !primaryCandidates.includes(c)),
    [alsoRawList, primaryCandidates]
  )

  // The match pass for the page on show: the page's text items flattened and
  // searched as one string (lib/textmatch.ts), giving the slices of each
  // item to mark. Runs whenever the page or the candidates change; the text
  // layer re-renders once it lands (the renderer below is keyed on it).
  const [pageMatch, setPageMatch] = React.useState<(PageMatch & { page: number }) | null>(null)
  React.useEffect(() => {
    const pdf = pdfRef.current
    if (!pdf || !numPages) return
    if (!primaryCandidates.length && !alsoCandidates.length) {
      setPageMatch({ page: pageNum, spans: new Map(), found: false })
      return
    }
    let cancelled = false
    pageItems(pdf, pageNum)
      .then((items) => {
        if (!cancelled) setPageMatch({ page: pageNum, ...matchPage(items, primaryCandidates, alsoCandidates) })
      })
      .catch(() => {
        if (!cancelled) setPageMatch({ page: pageNum, spans: new Map(), found: false })
      })
    return () => {
      cancelled = true
    }
  }, [numPages, pageNum, primaryCandidates, alsoCandidates])

  // Wrap each marked slice of a text-layer item in a <mark>; the slices are
  // in the ORIGINAL printed text (commas, Arabic digits), mapped back from the
  // normalised match. The value gets the strong mark (.cia-pdf-hit); row
  // context a faint one (.cia-pdf-also).
  const textRenderer = React.useCallback(
    ({ str, itemIndex }: { str: string; itemIndex: number }) => {
      const spans = pageMatch?.page === pageNum ? orderedSpans(pageMatch.spans.get(itemIndex)) : []
      if (!spans.length) return escapeHtml(str)
      let html = ""
      let at = 0
      for (const sp of spans) {
        // Text layer glyphs are transparent over the canvas — the mark's text
        // must stay transparent too, leaving only the tinted background.
        const cls = sp.primary ? "cia-pdf-hit" : "cia-pdf-also"
        const bg = sp.primary ? "rgba(250,204,21,0.55)" : "rgba(250,204,21,0.18)"
        html +=
          escapeHtml(str.slice(at, sp.start)) +
          `<mark class="${cls}" style="color:transparent;background-color:${bg};border-radius:2px;">` +
          `${escapeHtml(str.slice(sp.start, sp.end))}</mark>`
        at = sp.end
      }
      return html + escapeHtml(str.slice(at))
    },
    [pageMatch, pageNum]
  )

  // Server OCR-locate: ask CU for the value's polygons, jumping to the page it
  // was actually found on. The anchors (verbatim clause) go along as the weak
  // fallback. One shot per open — repeated failures would just re-bill OCR.
  const runCuFallback = React.useCallback(() => {
    if (cuTried.current || (!rawList.length && !alsoRawList.length && !anchorList.length)) return
    cuTried.current = true
    const target = pageNum
    setCuPage(target)
    setCuLoading(true)
    locateInDocument(request.claimId, request.index, target, rawList, alsoRawList, anchorList)
      .then((r) => {
        if (r.found && r.page && r.page !== target) {
          setCuPage(r.page)
          setPageNum(r.page)
        }
        setCuPolys(r.found ? r.polygons : [])
      })
      .finally(() => setCuLoading(false))
  }, [rawList, alsoRawList, anchorList, pageNum, request.claimId, request.index])

  // After the text layer lays out: scroll the hit into view; else search the
  // rest of the document for the value's page and jump there; else fall back
  // to server OCR-locate (scanned pages have an empty text layer).
  const onTextLayer = React.useCallback(() => {
    // The match pass for this page has not landed yet: its arrival re-renders
    // the text layer and brings us back here.
    if (pageMatch?.page !== pageNum) return
    const hit = scrollRef.current?.querySelector(".cia-pdf-hit")
    if (hit) {
      hit.scrollIntoView({ block: "center", behavior: "smooth" })
      return
    }
    if (!primaryCandidates.length && !alsoCandidates.length && !anchorList.length) return
    // The value is not in this page's text layer. Search the rest of the
    // document for THE VALUE only (never for the item code — that is how the
    // reader once landed on an unrelated clause), else OCR-locate it here.
    if (primaryCandidates.length && !docSearched.current && pdfRef.current) {
      docSearched.current = true
      findCandidatePage(pdfRef.current, primaryCandidates, pageNum).then((found) => {
        if (found) setPageNum(found) // re-render → the match pass marks it there
        else runCuFallback()
      })
      return
    }
    // Row context found on the cited page: keep it in view while OCR looks
    // for the value itself (a garbled digit run in the text layer).
    scrollRef.current?.querySelector(".cia-pdf-also")?.scrollIntoView({ block: "center", behavior: "smooth" })
    runCuFallback()
  }, [pageMatch, pageNum, primaryCandidates, alsoCandidates, anchorList, runCuFallback])

  // Bring the CU highlight into view once it arrives.
  React.useEffect(() => {
    if (cuPolys && cuPolys.length) {
      scrollRef.current
        ?.querySelector(".cia-cu-hit")
        ?.scrollIntoView({ block: "center", behavior: "smooth" })
    }
  }, [cuPolys])

  const pdfTools = (
    <>
      <div className="text-muted-foreground flex items-center gap-1 text-xs">
        <button
          type="button"
          onClick={() => setPageNum((p) => Math.max(1, p - 1))}
          disabled={pageNum <= 1}
          className="hover:bg-secondary rounded p-1 transition disabled:opacity-40"
          aria-label={t("Previous page", "الصفحة السابقة")}
        >
          <ChevronLeft className="size-4 rtl:rotate-180" />
        </button>
        <span className="tabular-nums">
          {pageNum}
          {numPages ? ` / ${numPages}` : ""}
        </span>
        <button
          type="button"
          onClick={() => setPageNum((p) => (numPages ? Math.min(numPages, p + 1) : p + 1))}
          disabled={numPages > 0 && pageNum >= numPages}
          className="hover:bg-secondary rounded p-1 transition disabled:opacity-40"
          aria-label={t("Next page", "الصفحة التالية")}
        >
          <ChevronRight className="size-4 rtl:rotate-180" />
        </button>
      </div>
      <ZoomControls
        onOut={() => setZoom((z) => Math.max(0.4, +(z - 0.15).toFixed(2)))}
        onIn={() => setZoom((z) => Math.min(3, +(z + 0.15).toFixed(2)))}
      />
    </>
  )

  return (
    <aside dir={dir} className={PANEL_CLASS}>
      <ViewerHeader request={request} tools={pdfTools} />
      <div
        ref={scrollRef}
        className="bg-muted/30 relative min-h-0 flex-1 overflow-auto p-3 [scrollbar-gutter:stable]"
      >
        <Document
          file={file}
          onLoadSuccess={(pdf) => {
            pdfRef.current = pdf as unknown as PdfProxy
            setNumPages(pdf.numPages)
          }}
          onLoadError={(e) => setError(e?.message || "Failed to load document")}
          loading={
            <Centered>
              <Loader2 className="text-muted-foreground size-5 animate-spin" />
            </Centered>
          }
          error={
            <Centered>
              <p className="text-muted-foreground max-w-xs text-center text-sm">
                {error || t("Couldn't load this document.", "تعذّر تحميل هذا المستند.")}
              </p>
            </Centered>
          }
          className="flex justify-center"
        >
          <div className="relative">
            <Page
              pageNumber={pageNum}
              width={pageWidth}
              scale={pageWidth ? undefined : 1}
              renderAnnotationLayer={false}
              customTextRenderer={textRenderer}
              onRenderTextLayerSuccess={onTextLayer}
              onRenderSuccess={(p) => setPageDims({ w: p.width, h: p.height })}
              loading={
                <Centered>
                  <Loader2 className="text-muted-foreground size-5 animate-spin" />
                </Centered>
              }
              className="shadow-sm"
            />
            {pageNum === cuPage && pageDims && cuPolys && cuPolys.length > 0 && (
              <svg
                className="pointer-events-none absolute left-0 top-0"
                width={pageDims.w}
                height={pageDims.h}
              >
                {cuPolys.map((poly, i) => (
                  <polygon
                    key={i}
                    className={i === 0 ? "cia-cu-hit" : undefined}
                    points={poly.map((pt) => `${pt.x * pageDims.w},${pt.y * pageDims.h}`).join(" ")}
                    fill="rgba(250,204,21,0.35)"
                    stroke="rgba(202,138,4,0.85)"
                    strokeWidth={1}
                  />
                ))}
              </svg>
            )}
          </div>
        </Document>
        {cuLoading && (
          <div className="bg-card border-border text-muted-foreground sticky bottom-2 mx-auto flex w-fit items-center gap-2 rounded-full border px-3 py-1 text-xs shadow-sm">
            <Loader2 className="size-3.5 animate-spin" />
            {t("Locating in document…", "جارٍ تحديد الموضع في المستند…")}
          </div>
        )}
      </div>
    </aside>
  )
}

function ImageReader({ request }: { request: PdfViewRequest }) {
  const { t, dir } = useLang()
  const [scale, setScale] = React.useState(1)
  // Images have no text layer — go straight to the server OCR-locate.
  const [cuPolys, setCuPolys] = React.useState<LocatePoint[][] | null>(null)
  const [cuLoading, setCuLoading] = React.useState(false)
  const cuTried = React.useRef(false)

  React.useEffect(() => {
    if (cuTried.current) return
    const rawList = buildRawList(request.highlight)
    const alsoRawList = buildRawList(undefined, request.highlightAlso)
    const anchors = request.highlightExtra?.trim() ? [request.highlightExtra.trim()] : []
    if (!rawList.length && !alsoRawList.length && !anchors.length) return
    cuTried.current = true
    setCuLoading(true)
    locateInDocument(request.claimId, request.index, 1, rawList, alsoRawList, anchors)
      .then((r) => setCuPolys(r.found ? r.polygons : []))
      .finally(() => setCuLoading(false))
  }, [request])

  return (
    <aside dir={dir} className={PANEL_CLASS}>
      <ViewerHeader
        request={request}
        tools={
          <ZoomControls
            onOut={() => setScale((s) => Math.max(0.25, +(s - 0.25).toFixed(2)))}
            onIn={() => setScale((s) => Math.min(5, +(s + 0.25).toFixed(2)))}
          />
        }
      />
      <div className="bg-muted/30 relative min-h-0 flex-1 overflow-auto p-3">
        <div className="relative mx-auto" style={{ width: `${Math.round(scale * 100)}%` }}>
          <img
            src={claimFileUrl(request.claimId, request.index)}
            alt={request.fileName ?? t("Document", "المستند")}
            className="block h-auto w-full shadow-sm"
          />
          {cuPolys && cuPolys.length > 0 && (
            <svg
              className="pointer-events-none absolute left-0 top-0 h-full w-full"
              viewBox="0 0 1 1"
              preserveAspectRatio="none"
            >
              {cuPolys.map((poly, i) => (
                <polygon
                  key={i}
                  points={poly.map((pt) => `${pt.x},${pt.y}`).join(" ")}
                  fill="rgba(250,204,21,0.35)"
                  stroke="rgba(202,138,4,0.85)"
                  strokeWidth={0.002}
                />
              ))}
            </svg>
          )}
        </div>
        {cuLoading && (
          <div className="bg-card border-border text-muted-foreground sticky bottom-2 mx-auto flex w-fit items-center gap-2 rounded-full border px-3 py-1 text-xs shadow-sm">
            <Loader2 className="size-3.5 animate-spin" />
            {t("Locating in document…", "جارٍ تحديد الموضع في المستند…")}
          </div>
        )}
      </div>
    </aside>
  )
}

function FallbackReader({ request }: { request: PdfViewRequest }) {
  const { t, dir } = useLang()
  return (
    <aside dir={dir} className={PANEL_CLASS}>
      <ViewerHeader request={request} />
      <div className="grid min-h-0 flex-1 place-items-center p-6 text-center">
        <div>
          <FileText className="text-muted-foreground/70 mx-auto size-10" />
          <p className="mt-3 break-all text-sm font-medium">{request.fileName}</p>
          <p className="text-muted-foreground mt-1 text-xs">
            {t(
              "Inline preview isn't available for this file type.",
              "المعاينة داخل الصفحة غير متاحة لهذا النوع من الملفات."
            )}
          </p>
          <a
            href={claimFileUrl(request.claimId, request.index)}
            target="_blank"
            rel="noreferrer"
            className="border-border bg-card mt-4 inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm font-medium transition hover:shadow-sm"
          >
            <Download className="size-4" />
            {t("Open / download", "فتح / تنزيل")}
          </a>
        </div>
      </div>
    </aside>
  )
}

function Centered({ children }: { children: React.ReactNode }) {
  return <div className="grid min-h-40 place-items-center py-10">{children}</div>
}
