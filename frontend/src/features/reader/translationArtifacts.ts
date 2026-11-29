import { apiRequest } from '../../api/client'
import { artifactUrl } from '../../api/plots'
import type { BBox } from './types'
import type { components } from '../../api/generated'

type Receipt = components['schemas']['TranslationPublication']
export type TranslationCheckpoint = components['schemas']['TranslationCheckpoint']
type ReviewItem = components['schemas']['TranslationReviewItem']
type ReviewPosition = {page_index:number; bbox:BBox|null}
export type TranslationReviewItem = Omit<ReviewItem,'source'|'targets'> & {
  source: ReviewPosition|null; targets: ReviewPosition[]
}
export type TranslationPublication = Omit<Receipt,'review_items'> & {review_items:TranslationReviewItem[]}
export type PagePair = { source_page_index: number; translated_page_index: number; continuation: number; endnote_source_pages?: number[] }
export type AlignmentAnchor = {
  block_id: string; role?:'text'|'formula'|'publication_note'; formula_id?:string; source_page_index: number; translated_page_index: number; source_bbox: BBox; translated_bbox: BBox
  source_parts?: {block_id:string; bbox:BBox; page_index?:number; column_index?:number}[]
}
export type Alignment = { project_id?:string; paper_id: string; document_version_id: string; target_language: string; pdf_artifact_id?:string; pages: PagePair[]; anchors: AlignmentAnchor[] }

/** A reference spanning columns or pages has one translated target, but no
 * original rectangle can safely cover the gutter or two different pages. */
export function sourceBoxes(anchor: AlignmentAnchor, page: number): BBox[] {
  if (!anchor.source_parts?.some(p => p.page_index !== undefined || p.column_index !== undefined))
    return anchor.source_page_index === page ? [anchor.source_bbox] : []
  const columns = new Map<number, BBox>()
  for (const part of anchor.source_parts) {
    if ((part.page_index ?? anchor.source_page_index) !== page) continue
    const column = part.column_index ?? 0, box = part.bbox, prior = columns.get(column)
    columns.set(column, prior ? {x0:Math.min(prior.x0,box.x0), y0:Math.min(prior.y0,box.y0),
      x1:Math.max(prior.x1,box.x1), y1:Math.max(prior.y1,box.y1)} : box)
  }
  return [...columns.values()]
}

const enc = encodeURIComponent
const index = (n: unknown): n is number => Number.isSafeInteger(n) && Number(n) >= 0
const box = (b: BBox) => b && [b.x0,b.x1,b.y0,b.y1].every(Number.isFinite) && b.x1 > b.x0 && b.y1 > b.y0

function position(value: components['schemas']['ReviewPosition']): ReviewPosition {
  if (!index(value.page_index) || (value.bbox && !box(value.bbox))) throw new Error('复核位置无效。')
  return {page_index:value.page_index,bbox:value.bbox ?? null}
}

async function loadTranslationListing(project: string, paper: string, version: string, signal: AbortSignal, pinnedPdf?: string | null) {
  const query = new URLSearchParams({ document_version_id: version, target_language: 'zh-CN' })
  if (pinnedPdf) query.set('pdf_artifact_id', pinnedPdf)
  const {items, checkpoint} = await apiRequest<components['schemas']['TranslationList']>(
    `/api/v1/projects/${enc(project)}/papers/${enc(paper)}/translations?${query}`, { signal })
  const item = items.find(row => (!row.project_id || row.project_id === project) && row.paper_id === paper &&
    row.document_version_id === version && row.target_language === 'zh-CN' &&
    row.pdf_artifact_id && row.alignment_artifact_id && (!pinnedPdf || row.pdf_artifact_id === pinnedPdf))
  if (!item) {
    if (pinnedPdf) throw new Error('此任务的固定译文不在当前版本的已发布结果中。')
    const matching = checkpoint && checkpoint.project_id === project && checkpoint.paper_id === paper &&
      checkpoint.document_version_id === version && checkpoint.target_language === 'zh-CN' &&
      index(checkpoint.translated_units) && index(checkpoint.total_units) && checkpoint.translated_units <= checkpoint.total_units &&
      Array.isArray(checkpoint.pending_page_indices) && checkpoint.pending_page_indices.every(index) &&
      Array.isArray(checkpoint.reasons) && checkpoint.reasons.every(reason => typeof reason === 'string')
    return {item:null, checkpoint:matching ? checkpoint : null}
  }
  const reviews = (item.review_items ?? []).map(review => ({
    ...review, source: review.source ? position(review.source) : null, targets: (review.targets ?? []).map(position),
  }))
  if (reviews.some(r=>!r.id || !r.block_id || !r.reason) || new Set(reviews.map(r=>r.id)).size !== reviews.length)
    throw new Error('复核清单的项目标识无效。')
  return {item:{...item, project_id:project, review_items:reviews}, checkpoint:null}
}

export async function loadTranslationPublication(project: string, paper: string, version: string, signal: AbortSignal, pinnedPdf?: string | null) {
  return (await loadTranslationListing(project,paper,version,signal,pinnedPdf)).item
}

export async function loadComparison(project: string, paper: string, version: string, signal: AbortSignal, pinnedPdf?: string | null) {
  const {item, checkpoint} = await loadTranslationListing(project,paper,version,signal,pinnedPdf)
  if (!item) return {pair:null, checkpoint}
  const mapping = await apiRequest<Alignment>(artifactUrl(enc(project), enc(item.alignment_artifact_id)), {signal})
  if ((mapping.project_id != null && mapping.project_id !== project) || mapping.paper_id !== paper ||
      mapping.document_version_id !== version || mapping.target_language !== item.target_language ||
      mapping.pdf_artifact_id !== item.pdf_artifact_id ||
      !mapping.pages?.length || !Array.isArray(mapping.anchors) ||
      mapping.pages.some(p => !index(p.source_page_index) || !index(p.translated_page_index) || !index(p.continuation) ||
        (p.endnote_source_pages !== undefined && (!Array.isArray(p.endnote_source_pages) || !p.endnote_source_pages.every(index)))) ||
      new Set(mapping.pages.map(p=>p.translated_page_index)).size !== mapping.pages.length ||
      mapping.anchors.some(a => !a.block_id || (a.source_bbox && !box(a.source_bbox)) ||
        (a.source_parts != null && (!Array.isArray(a.source_parts) || a.source_parts.some(part =>
          !part?.block_id || !box(part.bbox) || (part.page_index != null && !index(part.page_index)) ||
          (part.column_index != null && !index(part.column_index))))) ||
        (a.translated_bbox && !box(a.translated_bbox)) ||
        (a.source_page_index == null && a.translated_page_index == null) ||
        !mapping.pages.some(p => (a.source_page_index == null || p.source_page_index === a.source_page_index ||
          (a.role === 'publication_note' && p.endnote_source_pages?.includes(a.source_page_index))) &&
          (a.translated_page_index == null || p.translated_page_index === a.translated_page_index)))) {
    throw new Error('译文定位清单与当前文档版本不符。')
  }
  // Only complete links participate in synchronized paragraph navigation. A legacy
  // review keeps its available side separately, including a page without a box.
  const anchors = mapping.anchors.filter(a=>index(a.source_page_index) && index(a.translated_page_index) &&
    box(a.source_bbox) && box(a.translated_bbox))
  return {pair:{ item, mapping:{...mapping,anchors}, url: artifactUrl(enc(project), enc(item.pdf_artifact_id)) }, checkpoint:null}
}

export async function loadTranslation(project: string, paper: string, version: string, signal: AbortSignal, pinnedPdf?: string | null) {
  return (await loadComparison(project,paper,version,signal,pinnedPdf)).pair
}
