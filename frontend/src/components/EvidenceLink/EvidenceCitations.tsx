import { EvidenceLink } from './EvidenceLink'
import './citations.css'

/** IDs belong only to this returned claim, matrix field, node or edge. */
export function EvidenceCitations({ evidenceIds, projectId, label }: {
  evidenceIds?: readonly string[]
  projectId: string
  label: string
}) {
  const ids = [...new Set(evidenceIds ?? [])]
  return <span className="evidence-citations" role="group" aria-label={label}>
    <span className="muted">{ids.length ? `证据 ${ids.length} 条` : '证据不可用'}</span>
    {ids.map((id, index) => <EvidenceLink key={id} evidenceId={id} projectId={projectId} label={`[${index + 1}]`} />)}
  </span>
}
