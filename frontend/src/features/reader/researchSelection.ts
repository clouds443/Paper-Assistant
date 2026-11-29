import type { BBox } from './types'

/** PDF points, top-left origin, in the visible pane's document. */
export interface PdfRegionPick {
  box: BBox
  text?: string
  anchorId?: string
}

/** Original-document coordinates for the researcher, including for a translated selection. */
export interface SourcePick {
  page_index: number
  source_bbox?: BBox
  block_id?: string
  selected_text?: string
}

export interface ResearchContext extends SourcePick {
  paper_id: string
  document_version_id: string
}

export function enclosingRegion<T>(items: T[], region: BBox, boxOf: (item: T) => BBox): T | undefined {
  const matches = items.filter(item => {
    const box = boxOf(item)
    return box.x0 <= region.x0 + 1 && box.y0 <= region.y0 + 1 && box.x1 >= region.x1 - 1 && box.y1 >= region.y1 - 1
  })
  const area = (item: T) => { const b = boxOf(item); return (b.x1 - b.x0) * (b.y1 - b.y0) }
  return matches.sort((a, b) => area(a) - area(b))[0]
}

export const selectionExcerpt = (value: string) => Array.from(value.trim()).slice(0, 1000).join('')
