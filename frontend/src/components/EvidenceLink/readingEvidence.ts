import {tableLocator} from '../../api/tableLocator'
import type { EvidenceRef } from '../../api/endpoints'

export interface ReadingExcerpt {
  identity: string
  claimText: string
  quote: string
  /** Code-point offset within the frozen EvidenceRef.quote. */
  quoteStart?: number
}

export function excerptOffset(text: string, excerpt: ReadingExcerpt): number | null {
  if (!excerpt.quote.trim()) return null
  if (excerpt.quoteStart != null) {
    const start = excerpt.quoteStart
    if (!Number.isInteger(start) || start < 0) return null
    return Array.from(text).slice(start, start + Array.from(excerpt.quote).length).join('') === excerpt.quote ? start : null
  }
  const index = text.indexOf(excerpt.quote)
  if (index < 0 || index !== text.lastIndexOf(excerpt.quote)) return null
  return Array.from(text.slice(0, index)).length
}

/** Compare frozen source identity and text; a model's support rating may differ from the resolver's. */
export function sameEvidenceSource(left: EvidenceRef, right: EvidenceRef): boolean {
  const fields = ['evidence_id','source_id','document_version_id','page_index','block_id','start_char','end_char','quote','source_level','publication_id','revision_artifact_id'] as const
  const a=tableLocator(left), b=tableLocator(right)
  // Older results predate table geometry. Their frozen text identity still has to match.
  if (a) {
    const textFields = ['precision','table_label','caption','row_label','value','unit'] as const
    if (!b || textFields.some(key=>a[key]!==b[key]) ||
      JSON.stringify(a.column_headers ?? [])!==JSON.stringify(b.column_headers ?? []) ||
      JSON.stringify(a.column_path)!==JSON.stringify(b.column_path) || JSON.stringify(a.footnotes)!==JSON.stringify(b.footnotes)) return false
    for (const [first,second] of [[left.bbox,right.bbox],[a.table_bbox,b.table_bbox]]) {
      const axes = ['x0','y0','x1','y1'] as const
      if (axes.some(key=>first?.[key]!==second?.[key])) return false
    }
  }
  return fields.every(key => (left[key] ?? null) === (right[key] ?? null))
}
