/** Typed endpoint wrappers derived from the generated OpenAPI types. */

import { apiRequest } from './client'
import type { components } from './generated'

export type ProjectSummary = components['schemas']['ProjectSummary']
export type PaperSummary = components['schemas']['PaperSummary']
export type DocumentVersionSummary = components['schemas']['DocumentVersionSummary']
export type UploadReceipt = components['schemas']['UploadReceipt']
export type RunSummary = components['schemas']['RunSummary']

export function submitScanOcr(projectId: string, paperId: string, versionId: string, key: string) {
  const project = encodeURIComponent(projectId)
  const paper = encodeURIComponent(paperId)
  const version = encodeURIComponent(versionId)
  return apiRequest<RunSummary>(`/api/v1/projects/${project}/papers/${paper}/versions/${version}/ocr`, {
    method: 'POST', body: {}, headers: { 'Idempotency-Key': key },
  })
}
export type EvidenceRef = components['schemas']['EvidenceRef']
export type PaperContentResponse = components['schemas']['PaperContentResponse']
export type ParsedBlock = components['schemas']['ParsedBlock']
export type GroundedAnswer = components['schemas']['GroundedAnswer']
export type SkillSummary = components['schemas']['SkillSummary']
export type ReadyHealthResponse = components['schemas']['ReadyResponse']

export interface Page<T> {
  items: T[]
  next_cursor?: string | null
  total?: number | null
}

/**
 * View models with the collections OpenAPI marks optional made explicit.
 *
 * The generated schema keeps `default_factory` lists optional, which is correct
 * for partial responses but noisy in components; adapters normalise once, at the
 * network boundary, instead of `?? []` in every render.
 */
export interface PaperView extends Omit<PaperSummary, 'versions'> {
  versions: DocumentVersionSummary[]
}

export interface ContentView
  extends Omit<PaperContentResponse, 'blocks' | 'sections' | 'pages' | 'quality'> {
  blocks: ParsedBlock[]
  sections: NonNullable<PaperContentResponse['sections']>
  pages: NonNullable<PaperContentResponse['pages']>
  quality: NonNullable<PaperContentResponse['quality']> & {
    notes: string[]
    empty_pages: number[]
  }
}

export interface AnswerView
  extends Omit<GroundedAnswer, 'claims' | 'evidence' | 'warnings' | 'missing_information'> {
  claims: NonNullable<GroundedAnswer['claims']>
  evidence: NonNullable<GroundedAnswer['evidence']>
  warnings: string[]
  missing_information: string[]
}

function toPaper(paper: PaperSummary): PaperView {
  return { ...paper, versions: paper.versions ?? [] }
}

function toContent(content: PaperContentResponse): ContentView {
  const quality = content.quality
  return {
    ...content,
    blocks: content.blocks ?? [],
    sections: content.sections ?? [],
    pages: content.pages ?? [],
    quality: quality
      ? { ...quality, notes: quality.notes ?? [], empty_pages: quality.empty_pages ?? [] }
      : {
          status: 'parsed',
          page_count: 0,
          text_pages: 0,
          empty_pages: [],
          notes: [],
        },
  }
}

function toAnswer(answer: GroundedAnswer): AnswerView {
  return {
    ...answer,
    claims: answer.claims ?? [],
    evidence: answer.evidence ?? [],
    warnings: answer.warnings ?? [],
    missing_information: answer.missing_information ?? [],
  }
}

export interface PaginationOptions { cursor?: string; limit?: number }
export interface ProjectPaginationOptions extends PaginationOptions { order?: 'created' | 'recent_activity' }
function pageQuery(options: PaginationOptions): string {
  const query = new URLSearchParams({ limit: String(options.limit ?? 100) })
  if (options.cursor) query.set('cursor', options.cursor)
  return query.toString()
}

export function listProjects(signal?: AbortSignal, options: ProjectPaginationOptions = {}): Promise<Page<ProjectSummary>> {
  const query = new URLSearchParams(pageQuery(options))
  if (options.order) query.set('order', options.order)
  return apiRequest<Page<ProjectSummary>>(`/api/v1/projects?${query}`, { signal })
}

export function getProject(projectId: string, signal?: AbortSignal): Promise<ProjectSummary> {
  return apiRequest<ProjectSummary>(`/api/v1/projects/${projectId}`, { signal })
}

export function createProject(name: string, researchTopic?: string): Promise<ProjectSummary> {
  return apiRequest<ProjectSummary>('/api/v1/projects', {
    method: 'POST',
    body: { name, research_topic: researchTopic ?? null },
  })
}

export async function listPapers(projectId: string, signal?: AbortSignal, options: PaginationOptions & { query?: string } = {}): Promise<Page<PaperView>> {
  const query = new URLSearchParams(pageQuery(options))
  if (options.query) query.set('query', options.query)
  const page = await apiRequest<Page<PaperSummary>>(
    `/api/v1/projects/${projectId}/papers?${query}`,
    { signal },
  )
  return { ...page, items: page.items.map(toPaper) }
}

export async function uploadPaper(projectId: string, file: File, signal?: AbortSignal): Promise<UploadReceipt> {
  const form = new FormData()
  form.append('file', file, file.name)
  const response = await fetch(`/api/v1/projects/${projectId}/papers`, {
    method: 'POST',
    body: form,
    signal,
  })
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { error?: { code?: string; message?: string } }
      | null
    throw new Error(body?.error?.message ?? `upload failed with HTTP ${response.status}`)
  }
  return (await response.json()) as UploadReceipt
}

export async function getPaper(paperId: string, signal?: AbortSignal): Promise<PaperView> {
  return toPaper(await apiRequest<PaperSummary>(`/api/v1/papers/${paperId}`, { signal }))
}

export async function getPaperContent(
  paperId: string,
  pageIndex?: number,
  signal?: AbortSignal,
  versionId?: string,
): Promise<ContentView> {
  const suffix = pageIndex === undefined ? '' : `&page_index=${pageIndex}`
  const version = versionId === undefined ? '' : `&version_id=${encodeURIComponent(versionId)}`
  const content = await apiRequest<PaperContentResponse>(
    `/api/v1/papers/${paperId}/content?max_blocks=400${suffix}${version}`,
    { signal },
  )
  return toContent(content)
}

export function getEvidence(evidenceId: string, signal?: AbortSignal): Promise<EvidenceRef> {
  return apiRequest<EvidenceRef>(`/api/v1/evidence/${encodeURIComponent(evidenceId)}`, { signal })
}

export { listRuns, getRun, resumeRun, cancelRun } from './runs'

export async function askQuestion(
  projectId: string,
  question: string,
  paperIds: string[],
  signal?: AbortSignal,
): Promise<AnswerView> {
  const answer = await apiRequest<GroundedAnswer>(`/api/v1/projects/${projectId}/qa`, {
    method: 'POST',
    body: { question, paper_ids: paperIds, top_k: 6 },
    signal,
    timeoutMs: 120_000,
  })
  return toAnswer(answer)
}

export function listSkills(signal?: AbortSignal): Promise<SkillSummary[]> {
  return apiRequest<SkillSummary[]>('/api/v1/skills', { signal })
}

export function paperFileUrl(paperId: string, versionId?: string): string {
  const suffix = versionId ? `?version_id=${encodeURIComponent(versionId)}` : ''
  return `/api/v1/papers/${paperId}/file${suffix}`
}


export type PublicationRecord = { text: string; bbox?: components['schemas']['BBox'] | null }
export type PublicationPage = {
  page_index: number
  status: string
  native_blocks: PublicationRecord[]
  ocr_regions: PublicationRecord[]
}
export type OcrPublication = Omit<components['schemas']['OCRPublicationResponse'], 'revision'> & {
  revision: { pages: PublicationPage[] }
}

/** Published artifact (PDF or revision) served by the formal artifact route. */
export function artifactFileUrl(projectId: string, artifactId: string): string {
  return `/api/v1/projects/${encodeURIComponent(projectId)}/artifacts/${encodeURIComponent(artifactId)}`
}

export function getPublication(paperId: string, manifestId: string, versionId?: string | null, signal?: AbortSignal): Promise<OcrPublication> {
  const version = versionId ? `?${new URLSearchParams({ version_id: versionId })}` : ''
  return apiRequest<OcrPublication>(`/api/v1/papers/${encodeURIComponent(paperId)}/ocr-publications/${encodeURIComponent(manifestId)}${version}`, { signal })
}

export function getPublicationEvidence(paperId: string, publicationId: string, page: number, blockId: string, signal: AbortSignal): Promise<EvidenceRef> {
  const query = new URLSearchParams({ publication_id: publicationId, page_index: String(page), block_id: blockId })
  return apiRequest<EvidenceRef>(`/api/v1/papers/${encodeURIComponent(paperId)}/evidence?${query}`, { signal })
}
