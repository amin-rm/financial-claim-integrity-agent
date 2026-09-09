import { emitUnauthorized } from "@/lib/auth-bus"
import type {
  ChangeOrderExtract,
  Claim,
  ContractDoc,
  ContractExtract,
  DetectedAttachment,
  InvoiceExtract,
  RunResult,
  Stage,
} from "@/types/domain"

/** Build the error for a failed response. A 401 means the session cookie is
 *  gone/invalid — tell the auth layer so ProtectedRoute bounces to /login.
 *  Every call in this module fails through here, so one hook covers them all
 *  (the auth bootstrap/login flows in auth-api.ts use plain fetch instead). */
async function failure(res: Response, label: string, withBody = false): Promise<Error> {
  if (res.status === 401) emitUnauthorized()
  const body = withBody ? ` ${await res.text()}` : ""
  return new Error(`${label}: ${res.status}${body}`)
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path)
  if (!res.ok) throw await failure(res, path)
  return res.json() as Promise<T>
}

export interface RunStatus {
  running: boolean
  /** The wizard step the in-flight run belongs to. */
  step: number | null
  gates: string[]
  started_at: number | null
  elapsed_s: number
  /** The last run's failure, while recent — a reload during a run that
   *  then failed learns why. */
  error: string | null
}

export const api = {
  stages: () => get<Stage[]>("/api/stages"),
  claims: () => get<Claim[]>("/api/claims"),
  claim: (id: string) => get<Claim>(`/api/claims/${id}`),
  latestRun: (id: string) => get<RunResult | null>(`/api/claims/${id}/run`),
  /** Whether a gate run is in flight for the claim — a page that reloads
   *  mid-run shows that step as running and polls this until it lands. */
  runStatus: (id: string) => get<RunStatus>(`/api/claims/${id}/run/status`),
  /** Run every gate, or a cumulative subset for the guided step-by-step flow. */
  run: async (id: string, gates?: string[]): Promise<RunResult> => {
    const qs = gates?.length ? `?gates=${gates.join(",")}` : ""
    const res = await fetch(`/api/claims/${id}/run${qs}`, { method: "POST" })
    if (!res.ok) throw await failure(res, `run ${id}`, true)
    return res.json() as Promise<RunResult>
  },
  submit: async (form: FormData): Promise<Claim> => {
    const res = await fetch("/api/submissions", { method: "POST", body: form })
    if (!res.ok) throw await failure(res, `submit`, true)
    return res.json() as Promise<Claim>
  },
  /** Persist the wizard position so a closed tab resumes where it left off. */
  setProgress: async (id: string, step: number): Promise<void> => {
    const fd = new FormData()
    fd.append("step", String(step))
    await fetch(`/api/claims/${id}/progress`, { method: "POST", body: fd })
  },
  /** Read one invoice for form autofill; null = no reader (mock engine).
   *  A read that finds no invoice in the pages comes back with
   *  is_invoice=false and looks_like naming what the document resembles. */
  extractInvoice: async (file: File): Promise<InvoiceExtract | null> => {
    const fd = new FormData()
    fd.append("invoice", file)
    const res = await fetch("/api/extract/invoice", { method: "POST", body: fd })
    if (!res.ok) throw await failure(res, `extract`, true)
    return res.json() as Promise<InvoiceExtract | null>
  },
  /** Read the contract / BoQ file(s) for the step-2 suggestions (contract
   *  value, end date) — one combined document or several files fused;
   *  null = no reader (mock engine). */
  extractBoq: async (files: File[]): Promise<ContractExtract | null> => {
    const fd = new FormData()
    for (const f of files) fd.append("contract_boq", f)
    const res = await fetch("/api/extract/boq", { method: "POST", body: fd })
    if (!res.ok) throw await failure(res, `extract`, true)
    return res.json() as Promise<ContractExtract | null>
  },
  /** Read the change-order file(s) for the step-2 card — one letter per
   *  order or several orders in one letter, fused and de-duplicated by
   *  number. An empty list with looks_like set means the pages hold no
   *  change order; null = no reader (mock engine). */
  extractChangeOrders: async (files: File[]): Promise<ChangeOrderExtract | null> => {
    const fd = new FormData()
    for (const f of files) fd.append("change_order", f)
    const res = await fetch("/api/extract/change_order", { method: "POST", body: fd })
    if (!res.ok) throw await failure(res, `extract`, true)
    return res.json() as Promise<ChangeOrderExtract | null>
  },
  /** Identify uploaded vendor-file documents (CR, zakat, award letter, ...)
   *  and lift their identity fields. Heuristic-only under the mock engine. */
  /** Step 2: the contract end date from its term clause + the commencement
   *  minutes' date — computed server-side with the derivation attached. */
  deriveEndDate: async (
    contract: ContractDoc,
    minutes: { commencement_date: string; file_name: string; page?: number }
  ): Promise<ContractDoc> => {
    const res = await fetch("/api/extract/end_date", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ contract, ...minutes }),
    })
    if (!res.ok) throw await failure(res, `extract`, true)
    return res.json() as Promise<ContractDoc>
  },

  extractAttachments: async (files: File[]): Promise<DetectedAttachment[]> => {
    const fd = new FormData()
    for (const f of files) fd.append("files", f)
    const res = await fetch("/api/extract/attachments", { method: "POST", body: fd })
    if (!res.ok) throw await failure(res, `extract`, true)
    return res.json() as Promise<DetectedAttachment[]>
  },
  /** Attach later-step documents / ERP context to an existing submission. */
  update: async (id: string, form: FormData): Promise<Claim> => {
    const res = await fetch(`/api/submissions/${id}`, { method: "POST", body: form })
    if (!res.ok) throw await failure(res, `update ${id}`, true)
    return res.json() as Promise<Claim>
  },
}

/** Inline URL for one of a claim's staged source files (PDF viewer / images). */
export function claimFileUrl(claimId: string, index: number): string {
  return `/api/claims/${claimId}/files/${index}`
}

/** One point of an OCR-located polygon, in page fractions (0..1). */
export interface LocatePoint {
  x: number
  y: number
}

export interface LocateResult {
  found: boolean
  polygons: LocatePoint[][]
  page?: number | null // where the value was ACTUALLY found
}

/** OCR-locate a value on a staged document page — the viewer's fallback for
 *  scanned pages with no text layer. `values` = renderings of THE value (found
 *  first, on the cited page then its neighbours); `also` = row context (item
 *  code, unit price) tried on the cited page only; `anchors` = the verbatim
 *  clause, used to pick between several occurrences, then as a last resort.
 *  Degrades to found=false on any error. */
export async function locateInDocument(
  claimId: string,
  index: number,
  page: number,
  values: string[],
  also: string[] = [],
  anchors: string[] = []
): Promise<LocateResult> {
  try {
    const res = await fetch(`/api/claims/${claimId}/files/${index}/locate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page, values, also, anchors }),
    })
    if (!res.ok) {
      if (res.status === 401) emitUnauthorized()
      return { found: false, polygons: [] }
    }
    return (await res.json()) as LocateResult
  } catch {
    return { found: false, polygons: [] }
  }
}

/** Zip of the documents that took part in the matching (invoice, contract/BoQ,
 *  acceptance document) — a plain link so the browser handles the download. */
export function exportUrl(claimId: string): string {
  return `/api/claims/${claimId}/export`
}
