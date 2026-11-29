/** Durable run requests; mutation identities are captured by the controller. */
import { apiRequest } from './client'
import type { components } from './generated'
export type RunSummary = components['schemas']['RunSummary']
export type RunDetail = components['schemas']['RunDetail']
export type ResumeRunResponse = components['schemas']['ResumeRunResponse']
export type RunStepSummary = components['schemas']['RunStepSummary']
export type RunStepDetail = components['schemas']['RunStepDetail']
export type CreateBody = { task_type: string; message: string; paper_ids: string[]; dataset_ids: string[]; options: Record<string, unknown> }
export type PendingCreate = { projectId: string; idempotencyKey: string; body: CreateBody }
export type PendingResume = { runId: string; interruptId: string; resumeNonce: string; answer: Record<string, unknown> }
/** Persist the adapter's route and payload so reload cannot send a different request. */
export type CapturedCreate = PendingCreate & { adapterId: string; route: string; requestBody: unknown }
export interface CreateAdapter { id: string; route: (projectId: string) => string; body: (input: CreateBody) => unknown }
export const agentCreateAdapter: CreateAdapter = {
  id: 'agent-v1', route: id => `/api/v1/projects/${encodeURIComponent(id)}/agent-runs`, body: input => input,
}
export function listRuns(
  projectId: string,
  signal?: AbortSignal,
  options: { limit?: number; operation?: string } = {},
) {
  const query = new URLSearchParams({ limit: String(options.limit ?? 50) })
  if (options.operation) query.set('operation', options.operation)
  return apiRequest<{ items: RunSummary[]; next_cursor?: string | null }>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/runs?${query}`,
    { signal },
  )
}
export function getRun(runId: string, signal?: AbortSignal): Promise<RunDetail> {
  return apiRequest(`/api/v1/runs/${encodeURIComponent(runId)}`, { signal })
}
export function getRunSteps(runId: string, signal?: AbortSignal): Promise<RunStepSummary[]> {
  return apiRequest(`/api/v1/runs/${encodeURIComponent(runId)}/steps`, { signal })
}
export function getRunStep(runId: string, stepId: string, attempt: number, signal?: AbortSignal): Promise<RunStepDetail> {
  if (!Number.isInteger(attempt) || attempt < 1) throw new Error('attempt 必须为正整数')
  return apiRequest(`/api/v1/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(stepId)}?attempt=${attempt}`, { signal })
}
export function postCreate(operation: CapturedCreate, signal?: AbortSignal): Promise<RunSummary> {
  return apiRequest(operation.route, { method: 'POST', body: operation.requestBody, headers: { 'Idempotency-Key': operation.idempotencyKey }, signal })
}
export function resumeRun(operation: PendingResume, signal?: AbortSignal): Promise<ResumeRunResponse> {
  return apiRequest(`/api/v1/runs/${encodeURIComponent(operation.runId)}/resume`, { method: 'POST',
    body: { interrupt_id: operation.interruptId, resume_nonce: operation.resumeNonce, answer: operation.answer }, signal })
}
export function cancelRun(runId: string, reason = 'requested from UI', signal?: AbortSignal): Promise<RunSummary> {
  return apiRequest(`/api/v1/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST', body: { reason }, signal })
}
export type VerifiedAnswerQuote = components['schemas']['VerifiedAnswerQuote']
export function getAnswerFormatFailure(runId: string, signal?: AbortSignal) {
  return apiRequest<components['schemas']['ReaderAnswerFormatFailure']>(
    `/api/v1/runs/${encodeURIComponent(runId)}/answer-format-failure`, {signal})
}
export function regenerateReaderAnswer(runId: string, signal?: AbortSignal) {
  return apiRequest<RunSummary>(`/api/v1/runs/${encodeURIComponent(runId)}/regenerate-answer`, {method:'POST',signal})
}
