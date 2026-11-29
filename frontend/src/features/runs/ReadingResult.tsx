import { useEffect, useMemo, useState } from 'react'
import { getPaperContent } from '../../api/endpoints'
import {TableResults} from './TableResults'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { ReadingEvidenceActions } from '../../components/EvidenceLink/ReadingEvidenceActions'
import { type ReadingAnalysis, type GroundedFinding, type ReadingSource, readingFindings } from './readingFindings'
import './reading-result.css'

const stopReasons: Record<string,string> = {
  completed:'请求范围已处理',call_budget:'达到模型调用预算',token_budget:'达到 Token 预算',
  section_limit:'达到分段处理上限',no_sections:'当前范围缺少可读正文',error:'处理期间出现错误',
}
type FindingProps = {finding:GroundedFinding; projectId:string; identity:string; sections:ReadonlyMap<string,string> | null}
function FindingCard({finding,projectId,identity,sections}:FindingProps) {
  const {claim, category, sources} = finding
  const source=({evidence,quote,start,supporting}:ReadingSource) => <div className="reading-finding__source" key={JSON.stringify([evidence.evidence_id,start,quote])}>
      <p className="reading-finding__locator"><span>第 {(evidence.page_index ?? 0)+1} 页</span><span>{supporting?'补充引用段落':'关键原句'}</span>
        {evidence.start_char == null && <span>定位到段落</span>}</p>
      {!evidence.publication_id && sections?.get(evidence.block_id!) &&
        <p className="reading-finding__section">{sections.get(evidence.block_id!)}</p>}
      <blockquote>{quote}</blockquote>
      <ReadingEvidenceActions evidence={evidence} quote={quote} quoteStart={start} claimText={claim.text}
        identity={JSON.stringify([identity,claim.id])} projectId={projectId}/>
    </div>
  const supporting=sources.filter(s=>s.supporting)
  return <article className="reading-finding" data-claim-id={claim.id}>
    <header><span className="reading-finding__category">{category}</span><h4>{claim.text}</h4></header>
    {claim.scope && <p className="reading-finding__scope">适用范围 · {claim.scope}</p>}
    {sources.filter(s=>!s.supporting).map(source)}
    {supporting.length>0 && <details><summary>补充引用段落（{supporting.length}）</summary>{supporting.map(source)}</details>}
    {!!claim.limitations?.length && <details><summary>结论的适用条件</summary><ul>{claim.limitations.map((t,i)=><li key={i}>{t}</li>)}</ul></details>}
  </article>
}

export function ReadingResult({analysis, projectId, version, paperIds, identity, scopeLabel, status,runId}:
  {analysis:ReadingAnalysis;projectId:string;version?:string;paperIds?:string[];identity:string;scopeLabel:string;status:string;runId?:string}) {
  const findings = useMemo(() => readingFindings(analysis,version,paperIds),[analysis,version,paperIds])
  const {core,others,pending,author,observations,analysisLimits} = findings
  const sections = useReadingSections(findings, analysis.paper_id, analysis.document_version_id)
  const coverage = analysis.coverage_details
  const stop = coverage && stopReasons[coverage.stop_reason]
  const card = (finding:GroundedFinding) => <FindingCard key={finding.claim.id} finding={finding} projectId={projectId} identity={identity} sections={sections}/>
  const samePaper = (!version || analysis.document_version_id === version) &&
    (!paperIds?.length || paperIds.includes(analysis.paper_id))
  const refs = (ids?: string[]) => samePaper ? (analysis.evidence ?? []).filter(ref =>
    ids?.includes(ref.evidence_id) && ref.source_id === analysis.paper_id &&
    (!ref.document_version_id || ref.document_version_id === analysis.document_version_id)) : []
  const limits = new Set<string>()
  if (scopeLabel !== '全文') limits.add(scopeLabel === '历史范围未记录' ? scopeLabel : `本次分析仅覆盖${scopeLabel}。`)
  if (coverage?.stop_reason !== 'completed' && stop) limits.add(stop)
  if (coverage?.partial_sections?.length) limits.add('未读完的章节 · '+coverage.partial_sections.join('、'))
  const skipped = coverage?.skipped_sections?.filter(s => !coverage.partial_sections?.includes(s))
  if (skipped?.length) limits.add('未读章节 · '+skipped.join('、'))
  for (const line of analysisLimits) {
    if (coverage?.stop_reason === 'call_budget' && line === 'provider request allowance exhausted or reserved for synthesis') continue
    if (coverage?.skipped_sections?.length && line.startsWith('not all sections were read:')) continue
    if (line === 'document synthesis unavailable; only grounded section findings are retained')
      limits.add('本次未完成综合分析，已保留有原文依据的章节发现。')
    else limits.add(line)
  }
  return <div className="reading-report" aria-busy={sections === null}>
    <div className="reading-report__status" aria-label="精读进度">
      <div><span className="reading-report__state" data-state={status}>{({succeeded:'已完成', partial:'部分完成',failed:'失败',cancelled:'已取消'} as Record<string,string>)[status] ?? status}</span>
        <strong>{scopeLabel}</strong></div>
      {coverage && <><p>范围内处理 {coverage.processed_source_chars.toLocaleString('en-US')} / {coverage.total_source_chars.toLocaleString('en-US')} 个字符（{coverage.reading_mode==='full_document' && coverage.total_source_chars>0 ? Math.floor(1000*coverage.processed_source_chars/coverage.total_source_chars)/10 : Math.round(coverage.source_char_ratio*100)}%）</p>
        <p>已完整处理 {coverage.processed_sections} / {coverage.total_sections} 节{stop ? '，'+stop : ''}</p></>}
    </div>
    <section className="reading-report__core" aria-label="核心结论">
      <h3>核心结论{core.length > 0 && <span className="reading-report__count">{core.length} 条</span>}</h3>
      {analysis.research_question && <p>研究问题 · {analysis.research_question}</p>}
      {core.length ? <div className="reading-report__grid">{core.map(card)}</div> :
        <p className="hint">当前范围内还没有可定位的核心结论。</p>}
    </section>
    {others.length>0 && <details className="reading-report__more"><summary>其余发现（{others.length}）</summary>{others.map(card)}</details>}
    {samePaper && <TableResults run={runId} analysis={analysis} project={projectId} identity={identity}/>}
    <div className="reading-report__limits">
      <section aria-label="作者明确说明的局限"><h3>作者明确说明的局限</h3>{author.length ? author.map(card) :
        <p>本次所读范围未找到作者明确说明的局限。</p>}</section>
      <section aria-label="本次分析的限制"><h3>本次分析的限制</h3>{limits.size ?
        <ul>{[...limits].map(item=><li key={item}>{item}</li>)}</ul> : <p>本次结果未记录额外限制。</p>}</section>
    </div>
    {observations.length>0 && <details className="reading-report__more"><summary>分析观察（{observations.length}）</summary>
      <ul>{observations.map(item=><li key={item.id}>{item.text} {refs(item.evidence_ids).map(ref =>
        <EvidenceLink key={ref.evidence_id} evidence={ref} evidenceId={ref.evidence_id} projectId={projectId}
          label={ref.page_index == null ? '查看来源' : `查看第 ${ref.page_index + 1} 页证据`}/>)}</li>)}</ul></details>}
    {pending.length>0 && <details className="reading-report__more"><summary>待核对的发现（{pending.length}）</summary>
      <ul>{pending.map(({claim,reason})=><li key={claim.id}>{claim.text}<p className="hint">{reason}</p>
        {refs(claim.evidence_ids).map(ref => <details key={ref.evidence_id}><summary>查看已保存的引文{ref.page_index == null ? '' : ` · 第 ${ref.page_index + 1} 页`}</summary>
          <blockquote>{ref.quote}</blockquote></details>)}</li>)}</ul></details>}
    {!core.length && !pending.length && analysis.summary && <details className="reading-report__more">
      <summary>查看原始摘要</summary><p>{analysis.summary}</p></details>}
  </div>
}

// Section paths belong to parsed blocks in a specific version. A published
// OCR revision can use different blocks, so never label it from the base PDF.
function useReadingSections(findings:ReturnType<typeof readingFindings>, paper:string, version:string) {
  const [sections,setSections] = useState<Map<string,string> | null>(null)
  useEffect(() => {
    const abort = new AbortController()
    setSections(null)
    const pages = new Set<number>()
    for (const finding of [...findings.core, ...findings.others, ...findings.author]) {
      for (const {evidence} of finding.sources) {
        if (!evidence.publication_id && evidence.page_index != null) pages.add(evidence.page_index)
      }
    }
    void Promise.all([...pages].map(page =>
      getPaperContent(paper,page,abort.signal,version).then(content => {
        if (content.paper_id !== paper || content.document_version_id !== version || content.page_index !== page) return []
        return content.blocks.flatMap(block => block.page_index === page && block.section_path?.length
          ? [[block.block_id,block.section_path.join(' / ')] as const] : [])
      }).catch(() => [])
    )).then(paths => {
      if (!abort.signal.aborted) setSections(new Map(paths.flat()))
    })
    return () => abort.abort()
  },[findings,paper,version])
  return sections
}
