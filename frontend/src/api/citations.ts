import { apiRequest } from './client'
import type { components } from './generated'
export type Mention = components['schemas']['CitationMentionView']
export type Detail = components['schemas']['CitationMentionDetail']
export type Page = components['schemas']['CitationPageResponse']
export type Candidate = components['schemas']['PaperMatchCandidate']
export type Match = components['schemas']['ReferenceMatchView']
export type Graph = components['schemas']['CitationGraphResponse']
export function citationNodeTitle(node: Graph['nodes'][number]) {
  if (node.kind === 'external_reference' && !node.reference_entry_id) {
    const legacyToken = /^Unresolved reference\s+(.+)$/i.exec(node.title)?.[1]
    if (legacyToken) {
      const marker = /^\d+$/.test(legacyToken) ? `[${legacyToken}]` : legacyToken
      return `引用 ${marker} · 书目待核对`
    }
  }
  return node.title
}
export type Job = components['schemas']['CitationJobReceipt']
export type TargetLocation = components['schemas']['CitationTargetLocationView']
export type CitationReview = components['schemas']['CitationReviewView']
export type CitationReviewPage = components['schemas']['CitationReviewPage']
export type CitationReferencePage = components['schemas']['CitationReferenceResponse']
export type ReviewResolution = components['schemas']['CitationReviewResolution']
export type MappingCorrection = components['schemas']['CitationMappingCorrection']
export type MappingCandidatePage = components['schemas']['CitationMappingCandidatePage']
export type RunCitationSnapshot = components['schemas']['RunCitationSnapshot']
const enc = encodeURIComponent
const project = (p:string) => `/api/v1/projects/${enc(p)}`
export function citationMappingCandidates(p:string,snapshot:string,signal?:AbortSignal,cursor?:string|null):Promise<MappingCandidatePage> {
 const q=new URLSearchParams({limit:'50'});if(cursor)q.set('cursor',cursor)
 return apiRequest(`${project(p)}/citation-snapshots/${enc(snapshot)}/mapping-candidates?${q}`,{signal})
}
export function correctCitationMapping(p:string,link:string,payload:MappingCorrection):Promise<Detail['links'][number]['link']> {
 return apiRequest(`${project(p)}/citation-links/${enc(link)}/mapping`,{method:'PUT',body:payload})
}
export function readCitationReviews(p:string,snapshot:string,signal?:AbortSignal,cursor?:string|null):Promise<CitationReviewPage> {
 const q=new URLSearchParams({limit:'50'});if(cursor)q.set('cursor',cursor)
 return apiRequest(`${project(p)}/citation-snapshots/${enc(snapshot)}/reviews?${q}`,{signal})
}
export function citationReferences(p:string,paper:string,version:string,snapshot:string,signal?:AbortSignal,cursor?:string|null):Promise<CitationReferencePage> {
 const q=new URLSearchParams({version_id:version,snapshot_id:snapshot,limit:'200'});if(cursor)q.set('cursor',cursor)
 return apiRequest(`${project(p)}/papers/${enc(paper)}/references?${q}`,{signal})
}
export function referenceMatch(p:string,reference:string,signal?:AbortSignal):Promise<Match> {
 return apiRequest(`${project(p)}/reference-entries/${enc(reference)}/match`,{signal})
}
export function resolveCitationReview(p:string,review:string,payload:ReviewResolution):Promise<CitationReview> {
 return apiRequest(`${project(p)}/citation-reviews/${enc(review)}`,{method:'PUT',body:payload})
}
export function readRunCitations(p:string,run:string,step:string,attempt:number,resultRef:string,signal?:AbortSignal):Promise<RunCitationSnapshot> {
 const q=new URLSearchParams({step_id:step,attempt:String(attempt),result_ref:resultRef})
 return apiRequest(`${project(p)}/runs/${enc(run)}/citations?${q}`,{signal})
}
export function citationPage(p:string,a:string,v:string,page:number,snapshot?:string|null,signal?:AbortSignal,cursor?:string|null):Promise<Page> {
 const q=new URLSearchParams({version_id:v,page_index:String(page),limit:'200'}); if(snapshot)q.set('snapshot_id',snapshot);if(cursor)q.set('cursor',cursor)
 return apiRequest(`${project(p)}/papers/${enc(a)}/citations?${q}`,{signal})
}
export function citationDetail(p:string,m:string,snapshot?:string|null,signal?:AbortSignal):Promise<Detail> { return apiRequest(`${project(p)}/citation-mentions/${enc(m)}${snapshot?`?snapshot_id=${enc(snapshot)}`:''}`,{signal}) }
export function buildCitationIndex(p:string,a:string,v:string,signal?:AbortSignal):Promise<Job> { return apiRequest(`${project(p)}/papers/${enc(a)}/citation-index`,{method:'POST',body:{version_id:v,force:false,retry_failed:true},signal}) }
export function searchMatches(p:string,r:string,query:string|null,signal?:AbortSignal):Promise<{reference_entry_id:string,items:Candidate[]}> {return apiRequest(`${project(p)}/reference-entries/${enc(r)}/match-search`,{method:'POST',body:{query,limit:10},signal})}
export function correctMatch(p:string,r:string,target:string|null,decision:'confirm'|'reject'|'clear',revision:number):Promise<Match> {return apiRequest(`${project(p)}/reference-entries/${enc(r)}/match`,{method:'PUT',body:{target_paper_id:target,decision,revision}})}
export function citationNetwork(p:string,paper?:string,depth=1,signal?:AbortSignal):Promise<Graph> { const q=new URLSearchParams({depth:String(depth),max_nodes:'100',max_edges:'300'});if(paper)q.set('paper_id',paper);return apiRequest(`${project(p)}/citation-network?${q}`,{signal}) }
export function requestLocation(p:string,l:string,paper:string,version:string,signal?:AbortSignal):Promise<Job> {return apiRequest(`${project(p)}/citation-links/${enc(l)}/target-location`,{method:'POST',body:{target_paper_id:paper,target_document_version_id:version},signal})}
export function getLocation(p:string,l:string,paper:string,version:string,signal?:AbortSignal):Promise<TargetLocation|null> {return apiRequest(`${project(p)}/citation-links/${enc(l)}/target-location?${new URLSearchParams({target_paper_id:paper,target_document_version_id:version})}`,{signal})}
export function spanEvidence(paper:string,version:string,span:{block_id:string,start_char:number,end_char:number},signal?:AbortSignal):Promise<components['schemas']['EvidenceRef']> {return apiRequest(`/api/v1/papers/${enc(paper)}/evidence?${new URLSearchParams({version_id:version,block_id:span.block_id,start_char:String(span.start_char),end_char:String(span.end_char)})}`,{signal})}
