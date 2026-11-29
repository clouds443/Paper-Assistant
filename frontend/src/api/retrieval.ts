import { apiRequest } from './client'
import type { components } from './generated'
import type { RunSummary } from './endpoints'

export type RetrievalStatus = components['schemas']['RetrievalStatus'] & {
  /** Server-computed coverage of the published index (absent on older servers). */
  parsed_version_count?: number
  unindexed_parsed_version_count?: number
  stale?: boolean
}
export function getRetrievalStatus(projectId: string, signal?: AbortSignal) {
  return apiRequest<RetrievalStatus>(`/api/v1/projects/${projectId}/retrieval/status`, { signal })
}

export function searchPaperText(projectId: string, query: string, signal: AbortSignal) {
  return apiRequest<components['schemas']['EvidenceBundle']>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/retrieval/search?${new URLSearchParams({q: query, top_k: '8'})}`,
    { signal, timeoutMs: 60000 },
  )
}
/** The server resolves every parsed version in this project, including unloaded pages. */
export function buildProjectIndex(projectId: string, signal?: AbortSignal) {
  return apiRequest<RunSummary>(`/api/v1/projects/${projectId}/index`, {
    method: 'POST', body: {}, signal,
  })
}
