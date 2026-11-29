import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { readRunCitations, type RunCitationSnapshot } from '../../api/citations'
import { buildEvidenceReaderPath } from '../../components/EvidenceLink/evidenceRoute'
import type { RunController } from '../runs/useRunController'

const enc = encodeURIComponent
const paperPath = (paper: string, version: string, page = 1) => '/papers/'+enc(paper)+'?'+new URLSearchParams({version,page:String(page)})

/** Exact attempt identities fence both network reads and already rendered data. */
export function CitationRunResults({ controller }: { controller: RunController }) {
  const { run, steps, runVerified } = controller
  const signature = JSON.stringify(steps.filter(row => row.skill_id === 'paper.citation_chain')
    .map(row => [row.id,row.step_id,row.attempt,row.status,row.result_ref]))
  const identity = JSON.stringify([run?.project_id,run?.run_id,runVerified,signature])
  const [state, setState] = useState<{identity:string; items:RunCitationSnapshot[]; error:string}>({identity:'',items:[],error:''})
  useEffect(() => {
    const abort = new AbortController()
    setState({identity,items:[],error:''})
    if (!runVerified || !run) return () => abort.abort()
    const rows = steps.filter(row => row.skill_id === 'paper.citation_chain' && row.result_ref && ['succeeded','partial'].includes(row.status))
    void Promise.all(rows.map(async row => {
      const value = await readRunCitations(run.project_id,run.run_id,row.step_id,row.attempt,row.result_ref!,abort.signal)
      const source = value.result.source
      const detailSource = value.result.detail?.source
      if (value.project_id !== run.project_id || value.run_id !== run.run_id || value.step_id !== row.step_id ||
          value.attempt !== row.attempt || value.result_ref !== row.result_ref || value.result_ref !== row.id ||
          source.project_id !== run.project_id || (detailSource && (detailSource.id !== source.id ||
          detailSource.paper_id !== source.paper_id || detailSource.document_version_id !== source.document_version_id))) {
        throw new Error('引用结果身份不匹配')
      }
      return value
    })).then(items => {if(!abort.signal.aborted)setState({identity,items,error:''})})
      .catch(error => {if(!abort.signal.aborted)setState({identity,items:[],error:String(error)})})
    return () => abort.abort()
  // Persisted attempt identities are represented by signature, including result_ref.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity])
  if (!runVerified || !run || !steps.some(row => row.skill_id === 'paper.citation_chain')) return null
  const visible = state.identity === identity ? state : null
  return <section className="panel" aria-label="Agent 引用结果"><h2>Agent 引用结果</h2>
    <p>以下内容来自此任务的固定步骤结果；匹配、推荐与全文入口分别展示。</p>
    {visible?.error && <p role="alert">{visible.error}</p>}
    {visible?.items.map(snapshot => {
      const result = snapshot.result, source = result.source
      const mentions = result.detail ? [result.detail.mention] : (result.mentions??[])
      const locations = result.locations??[]
      return <article className="panel" key={snapshot.result_ref}><h3>{snapshot.step_id} · 第 {snapshot.attempt} 次尝试</h3>
        <p>操作：{result.operation} · 状态：{result.business_status}</p>
        <Link to={paperPath(source.paper_id,source.document_version_id,(mentions[0]?.source_spans[0]?.page_index??0)+1)}>打开来源论文</Link>
        <p>来源版本：{source.document_version_id} · 快照：{source.id}</p>
        {mentions.map(mention => <div key={mention.id}><blockquote>{mention.marker_text}</blockquote>
          {(mention.context_spans??[]).map((span,i) => <p key={i}>{span.quote}</p>)}
          <Link to={'/projects/'+enc(run.project_id)+'/citations/'+enc(mention.id)+'?snapshot='+enc(source.id)}>查看来源引用</Link>
        </div>)}
        {result.detail?.links.map(item => <div key={item.link.id}><h4>参考文献 {item.link.raw_target_token}</h4>
          <p>{item.reference?.raw_text??'参考文献未提取'}</p><p>映射：{item.link.mapping_status} · 匹配：{item.match?.match_status??'未匹配'}</p>
        </div>)}
        {result.selected_target_paper_id && result.selected_target_document_version_id &&
          !locations.some(location=>location.target_paper_id===result.selected_target_paper_id&&location.target_document_version_id===result.selected_target_document_version_id) &&
          <Link to={paperPath(result.selected_target_paper_id,result.selected_target_document_version_id)}>打开已匹配目标全文</Link>}
        {(result.candidates??[]).map(candidate => <div key={candidate.paper_id}><p>候选：{candidate.title}</p>
          {(candidate.versions??[]).filter(v => !['failed','deleted'].includes(v.status)).map(version => <Link key={version.document_version_id}
            to={paperPath(candidate.paper_id,version.document_version_id)}>打开候选版本 {version.document_version_id}</Link>)}
        </div>)}
        {locations.map(location => <div key={location.id}>
          <p>{location.location_kind==='recommended'?'推荐位置':location.location_kind==='full_document'?'全文入口':'明确位置'}</p>
          <Link to={paperPath(location.target_paper_id,location.target_document_version_id)}>打开目标全文</Link>
          {(location.evidence_refs??[]).map(evidence => {const path=buildEvidenceReaderPath(evidence);return path?<p key={evidence.evidence_id}><Link to={path}>查看相关原文：{evidence.quote}</Link></p>:null})}
        </div>)}
        {result.network && <ul>{result.network.edges.map(edge => <li key={edge.id}>
          {result.network!.nodes.find(n=>n.id===edge.source)?.title} → {result.network!.nodes.find(n=>n.id===edge.target)?.title} · {edge.count} 次
        </li>)}</ul>}
        {result.truncated && <p role="status">结果已截断，请缩小范围或继续分页查看。</p>}
        {[...(snapshot.warnings??[]),...(result.limitations??[])].map((warning,i)=><p key={i}>{warning}</p>)}
      </article>
    })}
  </section>
}
