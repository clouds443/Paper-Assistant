import { apiRequest } from './client'

export interface LiveHealth {
  status: 'ok'
}

export type CheckStatus = 'ok' | 'error' | 'unavailable' | 'not_configured' | 'not_started'

export interface HealthCheck {
  status: CheckStatus
  detail: string | null
  latency_ms: number | null
}

export interface ReadyHealth {
  status: 'ok' | 'degraded' | 'unavailable'
  request_id: string
  checks: Record<string, HealthCheck>
  capabilities: Record<string, boolean>
}

export function fetchLiveness(signal?: AbortSignal): Promise<LiveHealth> {
  return apiRequest<LiveHealth>('/api/v1/health/live', { signal, timeoutMs: 5_000 })
}

export function fetchReadiness(signal?: AbortSignal): Promise<ReadyHealth> {
  return apiRequest<ReadyHealth>('/api/v1/health/ready', { signal, timeoutMs: 5_000 })
}
