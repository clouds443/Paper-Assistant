import type { EvidenceRef } from './endpoints'

export function tableLocator(evidence?:EvidenceRef|null) {
  return evidence?.table_locator
}
