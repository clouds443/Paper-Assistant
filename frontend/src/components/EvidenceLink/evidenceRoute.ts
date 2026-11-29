import { tableLocator } from '../../api/tableLocator'
import type { EvidenceRef } from '../../api/endpoints'

/** IDs stay opaque; every locator field comes from the server EvidenceRef. */
export function buildEvidenceReaderPath(evidence: EvidenceRef): string | null {
  const { source_id, evidence_id, document_version_id, page_index, block_id, start_char, end_char } = evidence
  if (evidence.source_level !== 'full_text' || !source_id?.trim() || !evidence_id?.trim() ||
      !document_version_id?.trim() || (!block_id?.trim() && tableLocator(evidence)?.precision!=='page') || page_index == null ||
      !Number.isInteger(page_index) || page_index < 0) return null
  if ((start_char != null || end_char != null) &&
      (start_char == null || end_char == null || !Number.isInteger(start_char) ||
       !Number.isInteger(end_char) || start_char < 0 || end_char <= start_char)) return null
  return `/papers/${encodeURIComponent(source_id)}?evidence=${encodeURIComponent(evidence_id)}`
}
