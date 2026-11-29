import { describe, expect, it } from 'vitest'
import { findLayerSpan, resolveReadingSpan } from '../src/features/reader/readingQuote'

describe('deep reading evidence offsets', () => {
  const block = '🤖 One. Same. Same.'
  const evidence = { evidence_id: 'e', quote: 'Same. Same.', start_char: 7, end_char: 18 }
  const request = { evidenceId: 'e', quote: 'Same.', quoteStart: 6 }
  it('rechecks both server and short quote offsets using Unicode characters', () => {
    expect(resolveReadingSpan(block, evidence, request)).toEqual({ start: 13, end: 18 })
    expect(resolveReadingSpan(block, evidence, { ...request, evidenceId: 'other' })).toBeNull()
    expect(resolveReadingSpan(block, evidence, { ...request, quote: 'One.' })).toBeNull()
    expect(resolveReadingSpan('bad ' + block, evidence, request)).toBeNull()
  })
  it('finds the same occurrence despite layout whitespace and ligatures', () => {
    expect(findLayerSpan('ﬁt. Fit. Fit.', 'fit. Fit.\nFit.', { start: 10, end: 14 }))
      .toEqual({ start: 9, end: 13 })
    expect(findLayerSpan('Fit.Fit.', 'Other. Fit.', { start: 7, end: 11 })).toBeNull()
  })
  it('resolves a word hyphenated across two rendered lines without stripping lexical hyphens', () => {
    const native = 'We measured low-power engineered signals.'
    const rendered = 'We measured low-power engi-\nneered signals.'
    expect(findLayerSpan(rendered, native, {start:12,end:32})).toEqual({start:12,end:34})
    expect(findLayerSpan('low-power', 'lowpower', {start:0,end:8})).toBeNull()
  })
})
