import { ApiError, apiRequest } from './client'
import type { components } from './generated'
import type { RunSummary } from './runs'

export type ResourceScope = {project:string; paper:string; version:string}
type PaperVersion = {paper_id:string; document_version_id:string}
export type ResourcePreview = components['schemas']['ResourcePreview']
export type ResourceSubmission = components['schemas']['ResourceSubmit']
export type ResourceCheck = {
  channel:string; action:string; target:string; status:string; code?:string|null
  at:string; elapsed_ms?:number
}
export type ResourceAvailability = Record<'code'|'weights'|'data', 'confirmed'|'unreleased'|'unknown'>
type ResourceEvidence = {
  source:'paper'|'project_page'|'repository'|'search'|'community_report'|'user_link'; url:string; page:number|null
  quote:string; checked_at:string; resource?:keyof ResourceAvailability; resource_url?:string
}
export type ResourceCandidate = {
  url:string; title:string; kind:'repository'|'project_page'|'model'|'dataset'|'community_report'
  classification:'official'|'likely'|'third_party'|'uncertain'; reason:string; evidence:ResourceEvidence[]
  availability:ResourceAvailability; checked_at:string; license?:string|null; start_url?:string|null; revision?:string|null
}
export type ResourceResult = Omit<components['schemas']['ResourceResult'],'candidates'|'calls'|'availability'> & {
  candidates:ResourceCandidate[]; calls:ResourceCheck[]; availability:ResourceAvailability
}
export type ResourceRecord = Omit<components['schemas']['ResourceSnapshot'],'progress'|'result'> & {
  progress:ResourceCheck[]; result:ResourceResult|null
}

function base(scope:ResourceScope) {
  return '/api/v1/projects/'+encodeURIComponent(scope.project)+'/papers/'+encodeURIComponent(scope.paper)+'/external-resources'
}
function scoped<T extends PaperVersion>(value:T, scope:ResourceScope):T {
  if (value.paper_id!==scope.paper || value.document_version_id!==scope.version)
    throw new Error('资料记录与当前论文或文档版本不匹配。')
  return value
}
export async function previewResources(scope:ResourceScope, signal:AbortSignal) {
  const query = new URLSearchParams({document_version_id:scope.version})
  return scoped(await apiRequest<ResourcePreview>(base(scope)+'/preview?'+query, {signal}), scope)
}
export async function readResources(scope:ResourceScope, run:string|null, signal:AbortSignal) {
  const query = new URLSearchParams({document_version_id:scope.version})
  const route = run===null ? '/latest' : '/runs/'+encodeURIComponent(run)
  try {
    const record = scoped(await apiRequest<ResourceRecord>(base(scope)+route+'?'+query, {signal}), scope)
    if (!record.run_id || (run!==null && record.run_id!==run)) throw new Error('资料记录与指定任务不匹配。')
    return record
  } catch (error) {
    if (run===null && error instanceof ApiError && error.status===404) return null
    throw error
  }
}
export async function startResourceLookup(scope:ResourceScope, body:ResourceSubmission, identity:string, signal:AbortSignal) {
  const run = await apiRequest<RunSummary>(base(scope),{method:'POST',body,signal,headers:{'Idempotency-Key':identity}})
  if (!run.run_id || (run.project_id && run.project_id!==scope.project)) throw new Error('任务与当前项目不匹配。')
  return run.run_id
}
