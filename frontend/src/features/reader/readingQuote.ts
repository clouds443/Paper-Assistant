import type { EvidenceRef } from '../../api/endpoints'
import type { BBox } from './types'
import type { Rect } from './textLayer'

type Span = { start: number; end: number }
type Locator = Pick<EvidenceRef, 'evidence_id' | 'quote' | 'start_char' | 'end_char'>

/** A verified PDF URI may wrap across lines while the stored release statement does not. */
export function resourceStatementSpan(text: string, quote: string): Span | null {
  const chars = Array.from(text)
  const positions = chars.map((_, i) => i).filter(i => !/\s/u.test(chars[i]))
  const compact = positions.map(i => chars[i]).join('')
  const needle = quote.replace(/\s/gu, '')
  const index = compact.indexOf(needle)
  if (!needle || index < 0 || index !== compact.lastIndexOf(needle)) return null
  const start = Array.from(compact.slice(0,index)).length
  return {start:positions[start], end:positions[start+Array.from(needle).length-1]+1}
}

/** Router state is only a hint. Resolve it against this immutable evidence and block. */
export function resolveReadingSpan(block: string, evidence: Locator, hint: unknown): Span | null {
  if (!hint || typeof hint !== 'object' || !('quote' in hint) || typeof hint.quote !== 'string'
      || !hint.quote.trim() || !('evidenceId' in hint) || hint.evidenceId !== evidence.evidence_id
      || !('quoteStart' in hint) || typeof hint.quoteStart !== 'number' || !Number.isInteger(hint.quoteStart)
      || hint.quoteStart < 0 || evidence.start_char == null || evidence.end_char == null) return null
  const chars = Array.from(block)
  if (chars.slice(evidence.start_char, evidence.end_char).join('') !== evidence.quote) return null
  const start = evidence.start_char + hint.quoteStart
  const end = start + Array.from(hint.quote).length
  return end <= evidence.end_char && chars.slice(start, end).join('') === hint.quote ? { start, end } : null
}

// A layout may break a line or encode a ligature as a single glyph. Keep a
// reverse map into the original DOM text (DOM Range offsets are UTF-16).
function layoutText(text: string, joinWrappedWords = false) {
  let value = ''
  const starts: number[] = [], ends: number[] = []
  let offset = 0
  for (const char of text) {
    const discretionary = joinWrappedWords && char === '-' && /\p{L}/u.test(text.charAt(offset - 1))
      && text[offset + 1] === '\n' && /\p{Ll}/u.test(text.charAt(offset + 2))
    const folded = discretionary ? '' : char.normalize('NFKC').replace(/[\s\u00ad]/gu, '')
    for (let i = 0; i < folded.length; i++) {
      starts.push(offset)
      ends.push(offset + char.length)
    }
    value += folded
    offset += char.length
  }
  return { value, starts, ends }
}

/** Use the whole block to disambiguate repetitions. Fall back only to a unique match inside its box. */
export function findLayerSpan(layer: string, block: string, span: Span): Span | null {
  const chars = Array.from(block)
  const needle = layoutText(chars.slice(span.start, span.end).join('')).value
  if (!needle) return null
  const full = layoutText(block).value
  const prefix = layoutText(chars.slice(0, span.start).join('')).value.length
  for (const joinWrappedWords of [false, true]) {
    const rendered = layoutText(layer, joinWrappedWords)
    const blockStart = rendered.value.indexOf(full)
    let start = rendered.value.indexOf(needle)
    if (blockStart >= 0 && blockStart === rendered.value.lastIndexOf(full)) {
      start = blockStart + prefix
    } else if (start !== rendered.value.lastIndexOf(needle)) {
      continue
    }
    if (start >= 0 && rendered.value.startsWith(needle, start)) {
      return { start: rendered.starts[start], end: rendered.ends[start + needle.length - 1] }
    }
  }
  return null
}

export function readingQuoteRects(layer: HTMLElement, box: BBox, block: string, span: Span): Rect[] {
  const origin = layer.getBoundingClientRect()
  const pieces: { text: Text; start: number }[] = []
  let text = ''
  let previousY: number | undefined
  for (const child of layer.children) {
    const node = child.firstChild
    if (!(node instanceof Text)) continue
    const rect = child.getBoundingClientRect()
    const x = rect.left - origin.left + rect.width / 2
    const y = rect.top - origin.top + rect.height / 2
    if (x < box.x0 - 2 || x > box.x1 + 2 || y < box.y0 - 2 || y > box.y1 + 2) continue
    if (previousY !== undefined && Math.abs(y - previousY) > rect.height * 0.6) text += '\n'
    previousY = y
    pieces.push({ text: node, start: text.length })
    text += node.data
  }
  const match = findLayerSpan(text, block, span)
  if (!match) return []
  const boxes: Rect[] = []
  for (const piece of pieces) {
    const start = Math.max(0, match.start - piece.start)
    const end = Math.min(piece.text.length, match.end - piece.start)
    if (end <= start) continue
    const range = document.createRange()
    range.setStart(piece.text, start)
    range.setEnd(piece.text, end)
    for (const rect of range.getClientRects()) {
      if (rect.width > 0 && rect.height > 0) boxes.push({
        x: rect.left - origin.left, y: rect.top - origin.top, width: rect.width, height: rect.height,
      })
    }
  }
  return boxes
}
