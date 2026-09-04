import type { Claim } from "@/types/domain"

/** Index into claim.source_files of the document an extracted value came
 *  from: the file it names (`source_file`, set by the reader — a claim may
 *  hold the contract, the BoQ and appendices as separate files), else the
 *  first file of the given doc types. -1 when nothing fits. */
export function docIndexFor(
  claim: Claim | null | undefined,
  sourceFile: string | undefined,
  docTypes: string[]
): number {
  if (!claim) return -1
  if (sourceFile) {
    const byName = claim.source_files.findIndex((f) => f.path.split("/").pop() === sourceFile)
    if (byName !== -1) return byName
  }
  return claim.source_files.findIndex((f) => docTypes.includes(f.doc_type))
}

/** The basename an upload was staged under: the server replaces every
 *  character outside letters, digits, "_", ".", "-", the Arabic block and
 *  space with "_" ("طباعة (1).pdf" → "طباعة _1_.pdf"). Mirrors
 *  submissions._safe_name, so a detection that carries the upload's display
 *  name can still be matched to its file. */
export function stagedName(fileName: string): string {
  return fileName.replace(/[^\p{L}\p{N}_.\- ؀-ۿ]/gu, "_")
}

/** Index into claim.source_files of a vendor-file document: the upload it
 *  was read from (by its display name, then by its staged name), else the
 *  first file staged under its doc key. -1 when nothing fits. */
export function attachmentFileIndex(
  claim: Claim | null | undefined,
  fileName: string,
  docKey: string
): number {
  if (!claim) return -1
  const base = (path: string) => path.split("/").pop()
  for (const name of [fileName, stagedName(fileName)]) {
    const i = claim.source_files.findIndex((f) => base(f.path) === name)
    if (i !== -1) return i
  }
  return docKey ? claim.source_files.findIndex((f) => f.doc_type === `attachment:${docKey}`) : -1
}
