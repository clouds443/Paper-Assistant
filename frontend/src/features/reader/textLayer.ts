/**
 * Selectable/searchable text layer for the PDF viewers.
 *
 * The reader draws pages on a canvas, which is not selectable. This module turns
 * pdf.js text content into absolutely positioned spans that sit on top of the
 * canvas with transparent glyphs: dragging selects real text, copying yields the
 * page text, and search highlights are measured from the DOM (so they stay exact
 * at any zoom or page).
 */
import * as pdfjs from 'pdfjs-dist'
import type { PublicationRecord } from '../../api/endpoints'

export interface LayerItem {
  text: string
  left: number
  top: number
  fontSize: number
  fontFamily: string
  scaleX: number
}

export interface Rect {
  x: number
  y: number
  width: number
  height: number
}

type TextContent = Awaited<ReturnType<pdfjs.PDFPageProxy['getTextContent']>>

let measuring: CanvasRenderingContext2D | null = null

function measureWidth(text: string, fontFamily: string, fontSize: number): number {
  if (!measuring) measuring = document.createElement('canvas').getContext('2d')
  if (!measuring) return Math.max(1, text.length * fontSize * 0.5)
  measuring.font = `${fontSize}px "${fontFamily}"`
  return Math.max(1, measuring.measureText(text).width)
}

function withoutSpaces(text: string): string {
  return text.replace(/\s+/gu, '')
}

/**
 * Convert pdf.js text items into absolutely positioned spans for a page viewport
 * at ``scale`` CSS pixels per PDF point. Horizontal runs are width-fitted with
 * ``scaleX`` so the invisible glyphs stay directly over the painted ones.
 */
export function textLayerItems(
  content: TextContent, viewport: pdfjs.PageViewport, ocrRegions?: PublicationRecord[],
): LayerItem[] {
  const scale = viewport.scale
  const items: LayerItem[] = []
  const ocrByText = new Map<string, PublicationRecord[]>()
  if (viewport.rotation === 0) {
    for (const record of ocrRegions ?? []) {
      if (!record.bbox) continue
      const key = withoutSpaces(record.text)
      if (!key) continue
      const records = ocrByText.get(key) ?? []
      records.push(record)
      ocrByText.set(key, records)
    }
  }
  for (const raw of content.items) {
    const item = raw as { str?: string; transform?: number[]; width?: number; fontName?: string }
    if (!item.str || !item.transform) continue
    const tx = pdfjs.Util.transform(viewport.transform, item.transform)
    const fontSize = Math.hypot(tx[2], tx[3])
    if (!Number.isFinite(fontSize) || fontSize <= 0) continue
    const family = content.styles?.[item.fontName ?? '']?.fontFamily || 'sans-serif'
    const width = Math.max(0, (item.width ?? 0) * scale)
    // PDF.js can infer spaces between stretched OCR glyphs. Use the revision's
    // spelling only when the text, horizontal bounds and line location agree.
    const record = ocrByText.get(withoutSpaces(item.str))?.find(({ bbox }) => {
      if (!bbox) return false
      const [left, top] = viewport.convertToViewportPoint(viewport.viewBox[0] + bbox.x0, viewport.viewBox[3] - bbox.y0)
      const bottom = top + (bbox.y1 - bbox.y0) * scale
      return Math.abs(tx[4] - left) <= scale
        && Math.abs(width - (bbox.x1 - bbox.x0) * scale) <= scale
        && tx[5] >= top && tx[5] <= bottom + fontSize
    })
    const text = record?.text ?? item.str
    const measured = measureWidth(text, family, fontSize)
    items.push({
      text,
      left: tx[4],
      // tx[5] is the baseline; 0.8em above is where the glyph box starts.
      top: tx[5] - fontSize * 0.8,
      fontSize,
      fontFamily: family,
      scaleX: width > 0 ? Math.max(0.2, Math.min(6, width / measured)) : 1,
    })
  }
  return items
}

/** All text of the layer, in DOM order (used by "copy page"). */
export function layerText(root: HTMLElement | null): string {
  return root?.textContent ?? ''
}

/**
 * Rectangles (relative to ``root``) for every case-insensitive occurrence of
 * ``query``, grouped per occurrence. A Range per match gives exact per-line boxes
 * at the current zoom, and grouping lets the caller emphasise one occurrence.
 */
export function matchGroups(root: HTMLElement | null, query: string): Rect[][] {
  const needle = query.trim().toLowerCase()
  if (!root || !needle) return []
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const nodes: { node: Text; start: number }[] = []
  let full = ''
  let current: Node | null = walker.nextNode()
  while (current) {
    const text = current.nodeValue ?? ''
    if (text) {
      nodes.push({ node: current as Text, start: full.length })
      full += text
    }
    current = walker.nextNode()
  }
  if (!full) return []
  const lower = full.toLowerCase()
  const ranges: { start: number; end: number }[] = []
  let index = lower.indexOf(needle)
  while (index !== -1 && ranges.length < 500) {
    ranges.push({ start: index, end: index + needle.length })
    index = lower.indexOf(needle, index + needle.length)
  }
  const rootBox = root.getBoundingClientRect()
  const nodeAt = (offset: number) => {
    let found = nodes[0]
    for (const entry of nodes) {
      if (entry.start <= offset) found = entry
      else break
    }
    return found
  }
  const groups: Rect[][] = []
  for (const range of ranges) {
    const startNode = nodeAt(range.start)
    const endNode = nodeAt(range.end)
    if (!startNode || !endNode) continue
    const domRange = document.createRange()
    try {
      domRange.setStart(startNode.node, range.start - startNode.start)
      domRange.setEnd(endNode.node, range.end - endNode.start)
    } catch {
      continue
    }
    const boxes: Rect[] = []
    for (const rect of Array.from(domRange.getClientRects())) {
      if (rect.width < 1 || rect.height < 1) continue
      boxes.push({ x: rect.left - rootBox.left, y: rect.top - rootBox.top,
                   width: rect.width, height: rect.height })
    }
    if (boxes.length) groups.push(boxes)
  }
  return groups
}
