/**
 * Review / export / artifact endpoints.
 *
 * The view types below are normalised (collections are required, not optional), so
 * they are declared by hand; `_ContractGuard` makes the build fail if the generated
 * OpenAPI schema stops matching them, instead of letting the types drift silently.
 */

import { apiRequest } from './client'
import type { components } from './generated'
import type { EvidenceRef } from './endpoints'

export interface ReviewMatrixRow {
  paper_id: string
  cells: Record<string, string>
  comparability: 'comparable' | 'not_comparable' | 'unknown'
  group_key?: string | null
  field_evidence_ids?: Record<string, string[]>
}

export interface ReviewClaim {
  id: string
  text: string
  kind: components['schemas']['Claim']['kind']
  support_status: components['schemas']['Claim']['support_status']
  evidence_ids: string[]
}

export interface ReviewSectionView {
  title: string
  blueprint: string[]
  text: string
  claims: ReviewClaim[]
  warnings: string[]
}

export interface ReviewDocumentView {
  review_id: string
  project_id: string
  topic: string
  revision: number
  matrix: ReviewMatrixRow[]
  themes: string[]
  sections: ReviewSectionView[]
  warnings: string[]
  evidence?: EvidenceRef[]
}

export interface ExportResultView {
  export_id: string
  revision: string
  artifact_ids: Record<string, string>
  warnings: string[]
  pdf_unavailable_reason?: string | null
}

export function getLatestReview(
  projectId: string,
  topic?: string,
  signal?: AbortSignal,
): Promise<ReviewDocumentView> {
  const query = topic ? `?topic=${encodeURIComponent(topic)}` : ''
  return apiRequest<ReviewDocumentView>(`/api/v1/projects/${projectId}/reviews${query}`, { signal })
}

export function exportReview(
  projectId: string,
  formats: string[],
  topic?: string,
): Promise<ExportResultView> {
  return apiRequest<ExportResultView>(`/api/v1/projects/${projectId}/exports`, {
    method: 'POST',
    body: { formats, review_topic: topic ?? null },
  })
}

export function artifactUrl(projectId: string, artifactId: string): string {
  return `/api/v1/projects/${projectId}/artifacts/${artifactId}`
}

export type SelectedReview = components['schemas']['SelectedReview']
export type ReviewHistoryItem = components['schemas']['ReviewHistoryItem']
export function listReviewHistory(projectId: string, cursor?: string, signal?: AbortSignal) {
  const query = new URLSearchParams({ limit: '100' }); if (cursor) query.set('cursor', cursor)
  return apiRequest<{ items: ReviewHistoryItem[]; next_cursor?: string | null }>(`/api/v1/projects/${encodeURIComponent(projectId)}/reviews/history?${query}`, { signal })
}
export function getExactReview(projectId: string, reviewId: string, revision: number, signal?: AbortSignal): Promise<SelectedReview> {
  return apiRequest(`/api/v1/projects/${encodeURIComponent(projectId)}/reviews/${encodeURIComponent(reviewId)}?revision=${revision}`, { signal })
}

/**
 * Contract check: every field the UI renders must exist on the generated schema.
 *
 * This is deliberately a *name* check (`Exclude<...>`) rather than a full assignability
 * check: the generated schema marks `default_factory` collections optional, while the
 * view models require them, so `View extends Schema` does not hold even when the shapes
 * agree. Renaming or removing a backend field still fails `pnpm typecheck`.
 */
type MissingReviewFields = Exclude<
  keyof ReviewDocumentView,
  keyof components['schemas']['ReviewDocument']
>
type MissingExportFields = Exclude<
  keyof ExportResultView,
  keyof components['schemas']['ExportResult']
>
type MissingMatrixFields = Exclude<keyof ReviewMatrixRow, keyof components['schemas']['MatrixRow']>
const _reviewContract: MissingReviewFields extends never ? true : never = true
const _exportContract: MissingExportFields extends never ? true : never = true
const _matrixContract: MissingMatrixFields extends never ? true : never = true
void _reviewContract
void _exportContract
void _matrixContract
