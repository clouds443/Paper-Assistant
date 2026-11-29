import { apiRequest } from './client'
import type { components } from './generated'

export type ResearchDecision = components['schemas']['ResearchDecision']

export function getResearchDecisions(runId: string, signal: AbortSignal) {
  return apiRequest<components['schemas']['DecisionList']>(
    `/api/v1/runs/${encodeURIComponent(runId)}/research-decisions`, { signal },
  )
}
