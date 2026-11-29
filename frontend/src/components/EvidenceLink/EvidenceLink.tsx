import { useEffect } from 'react'
import type { EvidenceRef } from '../../api/endpoints'
import { useEvidence } from './EvidenceProvider'
export interface EvidenceLinkProps {
  evidenceId: string
  /** Called only by the drawer's explicit 查看原文 action. */
  onOpen?: (evidence: EvidenceRef) => void
  label?: string
  evidence?: EvidenceRef
  identity?: string
  projectId?: string
}
/** Compact citation; resolving and locating are separate explicit actions. */
export function EvidenceLink({ evidenceId, onOpen, label, evidence, projectId, identity }: EvidenceLinkProps) {
  const { seed, open } = useEvidence()
  useEffect(() => { if (evidence?.evidence_id === evidenceId) seed([evidence]) }, [seed, evidence, evidenceId])
  return <button type="button" className="evidence-trigger" data-reading-evidence-key={JSON.stringify([identity,evidenceId,label])} onClick={event => open({ evidenceId, evidence, projectId, trigger: event.currentTarget, onLocate: onOpen })}>{label ?? '[1]'}</button>
}
