import { useEffect } from 'react'
import type { EvidenceRef } from '../../api/endpoints'
import { useEvidence } from './EvidenceProvider'
import type { ReadingExcerpt } from './readingEvidence'

export function ReadingEvidenceActions({ evidence, projectId, ...reading }: ReadingExcerpt & {
  evidence: EvidenceRef
  projectId: string
}) {
  const { open, releaseReading, activeReadingTrigger } = useEvidence()
  useEffect(() => () => releaseReading(reading.identity, evidence.evidence_id),
    [releaseReading, reading.identity, evidence.evidence_id])
  return <div className="reading-evidence-actions">
    {(['locate', 'details'] as const).map(intent => {
      const key = JSON.stringify([reading.identity, evidence.evidence_id, reading.quoteStart ?? reading.quote, intent])
      return <button key={intent} type="button"
        className={intent === 'locate' ? 'button reading-evidence-locate' : 'button button--ghost'}
        data-reading-evidence-key={key}
        aria-expanded={intent === 'details' ? activeReadingTrigger === key : undefined}
        onClick={event => open({ evidenceId: evidence.evidence_id, evidence, projectId, reading, intent, trigger: event.currentTarget })}>
        {intent === 'locate' ? '定位原文' : '查看证据'}
      </button>
    })}
  </div>
}
