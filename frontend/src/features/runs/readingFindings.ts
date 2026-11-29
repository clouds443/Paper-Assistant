import type { EvidenceRef } from '../../api/endpoints'
import { buildEvidenceReaderPath } from '../../components/EvidenceLink/evidenceRoute'
import { wordingConflict } from './readingSourceAgreement'

type KeyQuote = { evidence_id: string; quote: string; start_in_quote?: number | null }
type Claim = {
  id: string; text: string; evidence_ids?: string[]; kind?: string; support_status?: string
  scope?: string; limitations?: string[]; key_quotes?: KeyQuote[]
}
export type ReadingAnalysis = {
  paper_id: string; document_version_id: string; summary?: string; research_question?: string | null
  contributions?: Claim[]; method_components?: Claim[]; experimental_findings?: Claim[]
  analyst_observations?: Claim[]; author_limitations?: Claim[]; missing_information?: string[]
  evidence?: EvidenceRef[]; synthesis_completed?: boolean | null
  coverage_details?: {reading_mode?:string;processed_source_chars: number; total_source_chars: number; source_char_ratio: number
    processed_sections: number; total_sections: number; partial_sections?: string[]; skipped_sections?: string[]; stop_reason: string}
}
export type ReadingSource = {evidence: EvidenceRef; quote: string; start: number; supporting?:boolean}
export type GroundedFinding = {claim: Claim; category: string; sources: ReadingSource[]}
type Unresolved = {claim: Claim; reason: string}

const sentenceBreaker = new Intl.Segmenter(undefined, {granularity:'sentence'})
const common = new Set('a an and are as at be by it in of on or that the their this to using was we which with'.split(' '))
function terms(text: string) {
  const result = new Set<string>()
  const words = text.toLowerCase().replace(/(\p{L})-\s+(?=\p{L})/gu, '$1').match(/[a-z\d]+|\p{Script=Han}+/gu) ?? []
  for (const word of words) {
    if (/\p{Script=Han}/u.test(word) && word.length > 1) {
      for (let i = 1; i < word.length; i++) result.add(word.slice(i - 1, i + 1))
    } else if (!common.has(word)) result.add(word)
  }
  return result
}

function sentences(evidence: EvidenceRef): ReadingSource[] {
  return [...sentenceBreaker.segment(evidence.quote)].map(part => {
    const quote = part.segment.trim()
    const start = Array.from(evidence.quote.slice(0, part.index + part.segment.indexOf(quote))).length
    return { quote, evidence, start }
  })
}
function latinTerms(text:string) {
  const words = text.toLowerCase().match(/[a-z][a-z0-9]*(?:-[a-z0-9]+)*/g) ?? []
  return [...new Set(words.filter(word => word.length > 2 && !common.has(word)))]
}
function contiguous(first:ReadingSource,last:ReadingSource):ReadingSource {
  const end = last.start + Array.from(last.quote).length
  return {...first,quote:Array.from(first.evidence.quote).slice(first.start,end).join('')}
}

// Historical results cite whole blocks. Use the sole complete sentence, or a
// distinctly matching original sentence. Ambiguous matches stay reviewable.
function legacyQuote(text: string, evidence: EvidenceRef): ReadingSource | undefined {
  const crossLanguage = /\p{Script=Han}/u.test(text) !== /\p{Script=Han}/u.test(evidence.quote)
  const vocabulary = crossLanguage ? new Set(latinTerms(text)) : terms(text)
  const candidates = sentences(evidence).map(part => {
    const words = crossLanguage ? new Set(latinTerms(part.quote)) : terms(part.quote)
    return {...part,matches:[...vocabulary].filter(word => words.has(word)).length}
  })
  const complete = candidates.filter(item => /[。！？.!?][”’"')\]]*$/u.test(item.quote) && item.quote.length <= 900)
  if (complete.length === 1 && candidates.length === 1) {
    const only = complete[0]
    // An evidence ID links a *block* to a claim. A single available sentence
    // does not prove a translation: require distinctive shared terminology.
    const minimum = crossLanguage ? 3 : Math.min(2, vocabulary.size)
    if (only.matches > 0 && only.matches >= minimum && only.matches >= vocabulary.size * .55) return only
  }
  complete.sort((a,b) => b.matches - a.matches)
  const best = complete[0]
  if (!best || best.matches < 3 || best.matches < vocabulary.size * .55 || best.matches <= (complete[1]?.matches ?? 0)) return
  if (crossLanguage && best.matches < vocabulary.size) {
    // A named method can refer to the framework defined in the preceding sentence.
    const index = candidates.indexOf(best)
    const previous = candidates[index-1]
    if (previous && /[。！？.!?]$/.test(previous.quote)) {
      const joined = contiguous(previous,best)
      const names = new Set(latinTerms(joined.quote))
      if (joined.quote.length <= 900 && [...vocabulary].every(word => names.has(word))) return joined
    }
  }
  return best
}

function exactQuote(key: KeyQuote, evidence: EvidenceRef, fullSynthesis=false): ReadingSource | undefined {
  if (!key.quote?.trim()) return
  let offset = key.start_in_quote
  if (offset == null) {
    const index = evidence.quote.indexOf(key.quote)
    if (index < 0 || index !== evidence.quote.lastIndexOf(key.quote)) return
    offset = Array.from(evidence.quote.slice(0,index)).length
  }
  const letters = Array.from(evidence.quote)
  const end = offset + Array.from(key.quote).length
  if (!Number.isInteger(offset) || offset < 0 || letters.slice(offset,end).join('') !== key.quote) return
  // The model may quote only the last clause, omitting a comparator or the
  // test setting. Display the intact source sentence when it can be bounded.
  const start = offset
  const covering = sentences(evidence).filter(s => s.start < end && s.start + Array.from(s.quote).length > start)
  if (!covering.length) return
  if (covering.length > 2) return fullSynthesis ? {quote:key.quote,start,evidence} : undefined
  const original = contiguous(covering[0],covering[covering.length-1])
  return original.quote.length <= 900 ? original : fullSynthesis ? {quote:key.quote,start,evidence} : undefined
}

// Synthesis can quote one sentence and cite other frozen paragraphs for the
// comparison, dataset or units. Expose those original passages with the claim.
function extendSynthesisContext(claim:Claim,sources:ReadingSource[],full:boolean) {
  if (!full) return
  const shown=sources.map(s=>s.quote).join('\n')
  const termsInClaim=latinTerms(claim.text)
  const inShown=new Set(latinTerms(shown))
  const missingTerms=termsInClaim.filter(term=>!inShown.has(term))
  const missingNumbers=wordingConflict(claim.text,shown)==='原句未覆盖结论中的数值、符号或单位'
  const refs=new Map(sources.map(s=>[s.evidence.evidence_id,s.evidence]))
  for(const ref of refs.values()) {
    if(sources.some(s=>s.evidence.evidence_id===ref.evidence_id && s.quote===ref.quote))continue
    if(missingNumbers || missingTerms.some(term=>latinTerms(ref.quote).includes(term)))
      sources.push({evidence:ref,quote:ref.quote,start:0,supporting:true})
  }
  sources.sort((a,b)=>Number(!!a.supporting)-Number(!!b.supporting))
}

const readingContext = /\b(?:excerpts?|extracts?|(?:given|provided|supplied) (?:text|range|section|passage|context)|reading (?:scope|budget))\b|(?:引文片段|给定|所给|节选|本次分析|本次阅读|所读范围|当前范围|提供的(?:原文|文本|片段))/i
const incompleteReading = /truncat|cut off|incomplet|mid.sentence|isolated|unavailable|cannot|insufficient|missing|exhausted|缺|截断|不足|未读|无法|耗尽/i
// During a partial read the first extracted observations may describe only the byline
// or a running page number. Keep those available without promoting them as findings.
function supplementaryObservation(item: GroundedFinding) {
  if (item.category !== '章节发现') return false
  if (item.sources.every(s => terms(s.quote).size === 0)) return true
  if (/(?:引文|原文|节选|段落).{0,20}(?:处未完|截断|不完整)|(?:source excerpt|passage).{0,32}(?:incomplete|truncated|cut off)/iu.test(item.claim.text)) return true
  if (item.sources.every(s => /^(?:\d+\s*)?https?:\/\/\S+\s*$/i.test(s.quote))) return true
  if (!item.sources.every(s => s.evidence.page_index === 0)) return false
  if (item.sources.every(s => /^\s*\d{1,4}\s*$/.test(s.quote))) return true
  if (/(?:电子邮件|联系邮箱|联系邮件)|\b(?:contact|author)\s+e-?mail\b/iu.test(item.claim.text) &&
      item.sources.some(s => /@[\w.-]+\.[a-z]{2,}/iu.test(s.quote))) return true
  return /^(?:(?:本节|该节)(?:给出的|列出的|所列的)?|本文的|该文的)?(?:论文标题|文章标题|本节标题|标题|作者署名|作者名单|所属机构|作者单位|作者(?:包括|为))|^(?:the\s+)?(?:(?:paper|article|section|listed)\s+)?(?:title|authors?|affiliations?|byline)\s+(?:is|are|include|includes|lists?|reads?)\b/iu.test(item.claim.text.trim())
}
function authorStatement(text:string) {
  const explicit = /\b(?:we|our (?:study|evaluation|experiments?|work|method|approach|model|sample))\b[^.!?]{0,95}\b(?:limited|limitation|did not|do not|cannot|have not|unable|restricted)\b(?!\s+(?:need|require))|\b(?:one|a|the) limitation of (?:this|our) (?:study|work|method|approach)\b|(?:我们|本文|本研究|该方法).{0,35}(?:尚未|未能|受限|局限|无法)/iu
  const evaluation = /\bwe\s+(?:have\s+)?(?:(?:only|exclusively|solely)\s+(?:evaluat|test|validat|stud|assess|train|collect)|(?:evaluat|test|validat|stud|assess|train|collect)\w*\b[^.!?]{0,70}\b(?:only|exclusively|solely)\b)|(?:我们|本文|本研究).{0,16}(?:仅|只)(?:在|对).{0,30}(?:评估|验证|测试|实验|训练)/iu
  return explicit.test(text) || evaluation.test(text)
}

export function readingFindings(analysis: ReadingAnalysis, version?: string, paperIds?: string[]) {
  const evidence = new Map(analysis.evidence?.map(e => [e.evidence_id,e]))
  const pending: Unresolved[] = []
  const analysisLimits = new Set<string>(analysis.missing_information)
  const author: GroundedFinding[] = []
  function resolve(claim: Claim, category: string): GroundedFinding | undefined {
    const reject = (reason: string) => { pending.push({claim,reason}); return undefined }
    if (claim.support_status !== 'supported' || claim.kind === 'hypothesis') return reject('证据支持程度尚待核对')
    const ids = [...new Set(claim.evidence_ids ?? [])]
    if (!ids.length) return reject('缺少关联证据')
    const fullSynthesis = analysis.coverage_details?.reading_mode==='full_document' && analysis.synthesis_completed===true && !!claim.key_quotes?.length
    if (claim.key_quotes?.some(key=>!ids.includes(key.evidence_id))) return reject('关键引文不属于本条结论的证据')
    const sources: ReadingSource[] = []
    for (const id of ids) {
      const ref = evidence.get(id)
      if (!ref) return reject('结果中缺少引用的证据记录')
      if (!analysis.document_version_id || analysis.document_version_id !== ref.document_version_id ||
          (version && version !== ref.document_version_id) || analysis.paper_id !== ref.source_id ||
          (paperIds?.length && !paperIds.includes(ref.source_id))) return reject('证据与任务的论文或版本不符')
      if (ref.support_status !== 'supports' || !ref.quote || !buildEvidenceReaderPath(ref)) return reject('原句或 PDF 定位信息不完整')
      const keys = claim.key_quotes?.filter(key => key.evidence_id === id) ?? []
      const matched = keys.length ? keys.map(key => exactQuote(key,ref,fullSynthesis)) :
        fullSynthesis ? [{evidence:ref,quote:ref.quote,start:0,supporting:true}] : [legacyQuote(claim.text,ref)]
      for (const source of matched) {
        if (!source) return reject('尚不能从证据段落确认对应原句')
        if (!sources.some(s => s.evidence.evidence_id === id && s.start === source.start && s.quote === source.quote)) sources.push(source)
      }
    }
    extendSynthesisContext(claim,sources,fullSynthesis)
    const conflict = wordingConflict(claim.text,sources.map(s => s.quote).join('\n'))
    if (conflict) return reject(conflict)
    if (/\p{Script=Han}/u.test(claim.text) && sources.every(s => !/\p{Script=Han}/u.test(s.quote))) {
      const anchors = latinTerms(claim.text)
      const body = new Set(sources.flatMap(s => latinTerms(s.evidence.quote)))
      const shown = new Set(sources.flatMap(s => latinTerms(s.quote)))
      if (anchors.some(term => body.has(term) && !shown.has(term))) return reject('关键原句未覆盖结论中提到的方法或条件')
    }
    return {claim,category,sources}
  }
  for (const item of analysis.author_limitations ?? []) {
    // A model can put a limitation of the experiment and a remark about the
    // supplied excerpt in the same field. Keep each statement's attribution.
    const pieces = [...sentenceBreaker.segment(item.text)].flatMap(s => s.segment.split(/[;；]/)).map(s => s.trim()).filter(Boolean)
    const belongsToReading = (text:string) => readingContext.test(text) && incompleteReading.test(text) &&
      !(authorStatement(text) && item.evidence_ids?.some(id => evidence.get(id)?.quote.includes(text)))
    const diagnostic = pieces.filter(belongsToReading)
    diagnostic.forEach(text => analysisLimits.add(text))
    const remaining = diagnostic.length ? pieces.filter(s => !diagnostic.includes(s)).join(' ') : item.text
    if (!remaining) continue
    const authored = remaining === item.text ? item : {...item,text:remaining}
    const finding = resolve(authored,'作者自述')
    if (finding && finding.sources.some(source => authorStatement(source.quote))) author.push(finding)
    else if (finding) pending.push({claim:authored,reason:'原句未明确说明这是作者自述的局限'})
  }
  const observations = analysis.analyst_observations ?? []
  const fallback = analysis.synthesis_completed === false ? observations.filter(c => c.kind === 'reported_fact') : []
  const groups = [
    ['主要贡献', analysis.contributions ?? []], ['实验发现', analysis.experimental_findings ?? []],
    ['研究方法', analysis.method_components ?? []], ['章节发现', fallback],
  ] as const
  const valid = groups.map(([category, claims]) => claims.flatMap(claim => {
    const result = resolve(claim,category)
    return result ? [result] : []
  }))
  const core: GroundedFinding[] = []
  const others: GroundedFinding[] = []
  const texts = new Set<string>()
  const spans = new Set<string>()
  // Interleave categories; a long list of contributions cannot hide experiments.
  for (let i = 0; i < Math.max(...valid.map(group => group.length)); i++) {
    for (const group of valid) {
      const item = group[i]
      if (!item) continue
      const textKey = item.claim.text.trim().toLowerCase().replace(/\s+/g,' ')
      if (texts.has(textKey)) continue
      texts.add(textKey)
      const spanKey = JSON.stringify(item.sources.map(s => [s.evidence.evidence_id,s.start,s.quote]).sort())
      if (core.length < 5 && !spans.has(spanKey) && !supplementaryObservation(item)) { core.push(item); spans.add(spanKey) }
      else others.push(item)
    }
  }
  return {core,others,author,pending,analysisLimits:[...analysisLimits],observations:observations.filter(c => !fallback.includes(c))}
}
