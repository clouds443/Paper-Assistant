/** Whole-document text search over a loaded pdf.js document. */
import type * as pdfjs from 'pdfjs-dist'

export interface DocumentHit {
  /** Zero-based page index. */
  page: number
  /** Index of the hit inside that page (0-based). */
  pageMatch: number
  preview: string
}

const PAGE_CACHE = new WeakMap<pdfjs.PDFDocumentProxy, Map<number, string>>()

async function pageText(document: pdfjs.PDFDocumentProxy, page: number): Promise<string> {
  let cache = PAGE_CACHE.get(document)
  if (!cache) {
    cache = new Map()
    PAGE_CACHE.set(document, cache)
  }
  const cached = cache.get(page)
  if (cached !== undefined) return cached
  const proxy = await document.getPage(page + 1)
  const content = await proxy.getTextContent()
  let text = ''
  for (const raw of content.items) {
    const item = raw as { str?: string }
    if (!item.str) continue
    text += item.str
  }
  cache.set(page, text)
  return text
}

/** Case-insensitive document search; ``limit`` caps pathological queries. */
export async function searchDocument(
  document: pdfjs.PDFDocumentProxy, query: string, limit = 300, signal?: AbortSignal,
): Promise<DocumentHit[]> {
  const needle = query.trim().toLowerCase()
  if (!needle) return []
  const hits: DocumentHit[] = []
  for (let page = 0; page < document.numPages && hits.length < limit; page++) {
    signal?.throwIfAborted()
    const text = await pageText(document, page)
    if (!text) continue
    const lower = text.toLowerCase()
    let pageMatch = 0
    let index = lower.indexOf(needle)
    while (index !== -1 && hits.length < limit) {
      const from = Math.max(0, index - 24)
      const to = Math.min(text.length, index + needle.length + 24)
      hits.push({ page, pageMatch, preview: text.slice(from, to).replace(/\s+/g, ' ') })
      pageMatch += 1
      index = lower.indexOf(needle, index + needle.length)
    }
  }
  return hits
}
