import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Link, useNavigate } from 'react-router-dom'
import { citationDetail, correctMatch, getLocation, requestLocation, searchMatches, spanEvidence, type Candidate, type Detail, type TargetLocation } from '../../api/citations'
import { getPaper } from '../../api/endpoints'
import { getRun } from '../../api/runs'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { buildEvidenceReaderPath } from '../../components/EvidenceLink/evidenceRoute'
import { CitationAgentAction } from './CitationAgentAction'
import { CitationMappingEditor } from './CitationMappingEditor'
import { CitationReviewPanel } from './CitationReviewPanel'
import './citation-panel.css'

export async function waitCitationJob(id:string,signal:AbortSignal) {
 for(let i=0;i<150;i++){
  if(signal.aborted)throw new Error('已取消')
  const run=await getRun(id,signal)
  if(run.status==='succeeded'||run.status==='partial')return
  if(['failed','cancelled','waiting_input'].includes(run.status))throw new Error(`引用任务未完成：${run.status}`)
  await new Promise<void>(resolve=>{
   const done=()=>{clearTimeout(timer);signal.removeEventListener('abort',done);resolve()}
   const timer=setTimeout(done,1000);signal.addEventListener('abort',done,{once:true})
  })
 }
 throw new Error('任务仍在运行，请稍后刷新')
}

const drawerMedia = '(max-width: 650px)'

function CitationDrawer({ children, onClose, mentionId }: { children: ReactNode; onClose: () => void; mentionId: string }) {
  const [modal, setModal] = useState(() => window.matchMedia?.(drawerMedia).matches ?? false)
  const host = useRef<HTMLDivElement>(null)
  const close = useRef<HTMLButtonElement>(null)
  const triggerRef = useRef<HTMLElement | null>(null)
  useEffect(() => {
    const media = window.matchMedia?.(drawerMedia)
    if (!media) return
    const sync = () => setModal(media.matches)
    media.addEventListener('change', sync)
    return () => media.removeEventListener('change', sync)
  }, [])
  useLayoutEffect(() => {
    const focused = document.activeElement
    // React may re-run layout effects after the drawer has already taken focus.
    if (focused instanceof HTMLElement && !host.current?.contains(focused)) {
      triggerRef.current = focused === document.body ? null : focused
    }
    const trigger = triggerRef.current
    close.current?.focus({ preventScroll: true })
    return () => {
      // A different drawer or a user action may take focus in the same render.
      queueMicrotask(() => {
        if (document.activeElement !== document.body) return
        const marker = Array.from(document.querySelectorAll<HTMLButtonElement>('.citation-overlay__mention[data-mention-id]'))
          .find(button => button.dataset.mentionId === mentionId && !button.closest('[hidden], [inert]'))
        // Route navigation can focus the page's main landmark before the
        // restored drawer mounts. The exact marker is the origin in that case.
        const restored = trigger?.isConnected && (!marker || trigger.matches('.citation-text')) ? trigger : marker
        restored?.focus({ preventScroll: true })
      })
    }
  }, [mentionId])
  useLayoutEffect(() => {
    if (!modal) return
    const previousOverflow = document.body.style.overflow
    const siblings = Array.from(document.body.children).filter(node => node !== host.current && !node.hasAttribute('inert'))
    const containFocus = (event: FocusEvent) => {
      if (!host.current?.contains(event.target as Node)) close.current?.focus({ preventScroll: true })
    }
    if (!host.current?.contains(document.activeElement)) close.current?.focus({ preventScroll: true })
    for (const sibling of siblings) sibling.setAttribute('inert', '')
    document.body.style.overflow = 'hidden'
    document.addEventListener('focusin', containFocus)
    return () => {
      document.removeEventListener('focusin', containFocus)
      document.body.style.overflow = previousOverflow
      for (const sibling of siblings) sibling.removeAttribute('inert')
    }
  }, [modal])

  return createPortal(<div ref={host}>
    <section className="citation-panel citation-panel--drawer" data-modal={modal || undefined}
      role={modal ? 'dialog' : 'region'} aria-label="引用详情" aria-modal={modal || undefined}
      onKeyDown={event => {
        if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          onClose()
          return
        }
        if (!modal || event.key !== 'Tab') return
        const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
          'button, a[href], input, select, textarea, summary, [tabindex]',
        )).filter(control => {
          if ((control.tabIndex < 0 && control.tagName !== 'SUMMARY') || control.matches(':disabled') || control.closest('[hidden]')) return false
          const folded = control.closest('details:not([open])')
          return !folded || folded.querySelector(':scope > summary') === control
        })
        const boundary = event.shiftKey ? controls[0] : controls.at(-1)
        if (document.activeElement === boundary) {
          event.preventDefault()
          const next = event.shiftKey ? controls.at(-1) : controls[0]
          next?.focus()
        }
      }}>
      <header className="citation-panel__header">
        <h2>引用详情</h2>
        <button ref={close} type="button" className="button" onClick={onClose}>关闭引用详情</button>
      </header>
      {children}
    </section>
  </div>, document.body)
}

export function CitationPanel({ projectId, mentionId, snapshotId, referenceId, onClose, expectedPaperId, expectedVersionId, onBeforeLeave }: {
  projectId: string; mentionId: string; snapshotId?: string | null; onClose?: () => void
  referenceId?: string | null
  expectedPaperId?: string; expectedVersionId?: string; onBeforeLeave?: () => void
}) {
  const [loaded, setLoaded] = useState<{ identity: object; detail: Detail } | null>(null)
  const [failure, setFailure] = useState<{ identity: object; error: unknown } | null>(null)
  const [reload, setReload] = useState(0)
  // A fresh identity fences rendering immediately, including A -> B -> A changes.
  const identity = useMemo(() => ({}), [projectId, mentionId, snapshotId, expectedPaperId, expectedVersionId, reload])
  const detail = loaded?.identity === identity ? loaded.detail : null
  const error = failure?.identity === identity ? failure.error : null
  const lifetime = useRef<AbortController | null>(null)
  const locationRequest = useRef<AbortController | null>(null)
  const navigate = useNavigate()
  useLayoutEffect(() => {
    const abort = new AbortController()
    lifetime.current = abort
    return () => { abort.abort(); locationRequest.current?.abort() }
  }, [identity])
  useEffect(() => {
    const signal = lifetime.current!.signal
    void citationDetail(projectId, mentionId, snapshotId, signal).then(data => {
      if (signal.aborted) return
      if (data.mention.id !== mentionId || data.source.project_id !== projectId ||
          (snapshotId && data.source.id !== snapshotId) ||
          (expectedPaperId && data.source.paper_id !== expectedPaperId) ||
          (expectedVersionId && data.source.document_version_id !== expectedVersionId)) {
        throw new Error('引用快照与来源不匹配')
      }
      setLoaded({ identity, detail: data })
    }).catch(caught => { if (!signal.aborted) setFailure({ identity, error: caught }) })
  }, [projectId, mentionId, snapshotId, expectedPaperId, expectedVersionId, identity])

  function closePanel() {
    lifetime.current?.abort()
    locationRequest.current?.abort()
    onClose?.()
  }

  async function locate(span: Detail['mention']['source_spans'][number]) {
    const scope = lifetime.current
    if (!detail || !span || !scope || scope.signal.aborted) return
    locationRequest.current?.abort()
    const abort = new AbortController()
    locationRequest.current = abort
    // Some transports can resolve after abort. Only the latest scope may navigate.
    const current = () => !abort.signal.aborted && !scope.signal.aborted && lifetime.current === scope && locationRequest.current === abort
    try {
      const evidence = await spanEvidence(detail.source.paper_id, detail.source.document_version_id, span, abort.signal)
      if (!current()) return
      const path = buildEvidenceReaderPath(evidence)
      if (!path) throw new Error('原文定位不可用')
      onBeforeLeave?.()
      if (current()) navigate(path)
    } catch (caught) {
      if (current()) setFailure({ identity, error: caught })
    } finally {
      if (locationRequest.current === abort) locationRequest.current = null
    }
  }

  const scope = lifetime.current
  const refresh = () => {
    if (scope && lifetime.current === scope && !scope.signal.aborted) setReload(value => value + 1)
  }
  const body = <div className="citation-panel__body">
    {error != null && <ErrorPanel error={error} title="引用不可用" />}
    {!detail && error == null && <p role="status">正在加载引用…</p>}
    {detail && <>
      <div className="citation-panel__source">
        <strong className="citation-panel__marker">{detail.mention.marker_text || detail.mention.source_spans.map(span => span.quote).join(' ')}</strong>
        <p>{[
          detail.mention.source_spans[0]?.page_index != null ? `第 ${detail.mention.source_spans[0].page_index + 1} 页` : null,
          ...(detail.mention.section_path ?? []),
        ].filter(Boolean).join(' · ')}</p>
      </div>
      <details className="citation-panel__context" open>
        <summary>引用上下文</summary>
        {(detail.mention.context_spans?.length ? detail.mention.context_spans : detail.mention.source_spans).map((span, index) =>
          <blockquote key={index}>{span.quote}</blockquote>)}
      </details>
      <div className="citation-panel__references" aria-label="被引论文">
        {detail.links.map(item => <ReferenceCard key={item.link.id} item={item} source={detail.source}
          bibliographyOpen={Boolean(referenceId && item.reference?.id === referenceId)}
          parentSignal={scope?.signal} projectId={projectId} onLocate={locate} onChange={refresh} onBeforeLeave={onBeforeLeave} />)}
      </div>
      <button type="button" className="button" onClick={() => void locate(detail.mention.source_spans[0])}
        disabled={!detail.mention.source_spans.length}>定位回来源</button>
      <details><summary>来源与版本详情</summary>
        <p>来源：{detail.source.paper_id} · 版本 {detail.source.document_version_id}</p>
      </details>
      {(detail.pending_review_count ?? 0) > 0 && <details><summary>待处理的人工复核</summary>
        <CitationReviewPanel key={detail.source.id} projectId={projectId} source={detail.source} onResolved={refresh} />
      </details>}
      <details><summary>Agent 操作</summary>
        <CitationAgentAction key={detail.source.id + detail.mention.id} projectId={projectId} paperId={detail.source.paper_id}
          versionId={detail.source.document_version_id} snapshotId={detail.source.id} mentionId={detail.mention.id} />
      </details>
    </>}
  </div>

  if (onClose) return <CitationDrawer onClose={closePanel} mentionId={mentionId}>{body}</CitationDrawer>
  return <section className="panel citation-panel" aria-label="引用详情"><h1>引用详情</h1>{body}</section>
}

const matchLabels = {
  matched: ['✓', '已匹配项目论文'],
  ambiguous: ['?', '待确认匹配'],
  not_found: ['–', '项目中未找到'],
  rejected: ['–', '已拒绝匹配'],
}
const referenceFields = { title: '标题', authors: '作者', year: '年份', venue: '出版来源', doi: 'DOI', arxiv_id: 'arXiv' } as const
const locationLabels = { recommended: '推荐阅读位置，待核对', full_document: '已提供目标全文', explicit: '明确位置' }
const locationStates = { ready: '', pending: '等待定位', failed: '定位失败', stale: '位置已过期', not_found: '未找到定位' }

function ReferenceCard({ item, source, parentSignal, projectId, onLocate, onChange, onBeforeLeave, bibliographyOpen }: {
  item: Detail['links'][number]; source: Detail['source']; parentSignal?: AbortSignal; projectId: string
  bibliographyOpen: boolean
  onLocate: (span: Detail['mention']['source_spans'][number]) => Promise<void>; onChange: () => void; onBeforeLeave?: () => void
}) {
  const [mappingOpen, setMappingOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [candidates, setCandidates] = useState<Candidate[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const [versions, setVersions] = useState<NonNullable<Candidate['versions']>>([])
  const [version, setVersion] = useState('')
  const [locations, setLocations] = useState<TargetLocation[]>(item.locations ?? [])
  const controller = useRef<AbortController | null>(null)
  const match = item.match
  const reference = item.reference
  const target = match?.match_status === 'matched' ? match.target_paper_id : null
  useEffect(() => () => controller.current?.abort(), [])
  useEffect(() => { setLocations(item.locations ?? []) }, [item.locations])
  useEffect(() => {
    if (!target) return
    const abort = new AbortController()
    const signal = parentSignal ? AbortSignal.any([parentSignal, abort.signal]) : abort.signal
    void getPaper(target, signal).then(paper => {
      if (signal.aborted) return
      if (paper.project_id !== projectId || paper.paper_id !== target) throw new Error('目标论文不属于当前项目')
      const available = paper.versions.filter(value => !['deleted', 'failed'].includes(value.status))
      if (!available.length) throw new Error('目标版本已删除或不可用')
      setVersions(available)
      setVersion(available[0].document_version_id)
    }).catch(caught => { if (!signal.aborted) setError(caught) })
    return () => abort.abort()
  }, [target, projectId, parentSignal])

  async function act(operation: (signal: AbortSignal) => Promise<void>) {
    if (controller.current || parentSignal?.aborted) return
    const abort = new AbortController()
    controller.current = abort
    const signal = parentSignal ? AbortSignal.any([parentSignal, abort.signal]) : abort.signal
    setBusy(true)
    setError(null)
    try {
      await operation(signal)
    } catch (caught) {
      if (!signal.aborted) setError(caught)
    } finally {
      if (controller.current === abort) {
        controller.current = null
        if (!signal.aborted) setBusy(false)
      }
    }
  }

  function changeVersion(value: string) {
    controller.current?.abort()
    controller.current = null
    setBusy(false)
    setError(null)
    setVersion(value)
  }

  function changeMatch(decision: 'confirm' | 'reject' | 'clear', paperId: string | null) {
    if (!reference) return
    void act(async signal => {
      await correctMatch(projectId, reference.id, paperId, decision, match?.revision ?? 0)
      if (!signal.aborted) onChange()
    })
  }

  const [icon, status] = !reference || item.link.mapping_status !== 'resolved'
    ? ['!', '书目条目待核对']
    : match ? matchLabels[match.match_status] : ['–', '尚未匹配']
  const visibleLocations = locations.filter(location => target && version && location.target_paper_id === target &&
    location.target_document_version_id === version)

  return <article className="citation-reference">
    <div className="citation-reference__label">
      <span>参考文献 {item.link.raw_target_token}</span>
      <span className="citation-reference__status" data-matched={match?.match_status === 'matched' || undefined}>
        <span aria-hidden="true">{icon}</span> <span>{status}</span>
      </span>
    </div>
    <h3>{reference?.title?.trim() || `参考文献 ${item.link.raw_target_token}`}</h3>
    {error != null && <ErrorPanel error={error} title="引用操作失败" />}
    {target && version && <div className="citation-reference__actions">
      <Link className="button button--primary" onClick={onBeforeLeave}
        to={`/papers/${encodeURIComponent(target)}?${new URLSearchParams({ version, page: '1' })}`}>打开目标全文</Link>
      <label>目标版本<select className="input" aria-label="目标版本" value={version} onChange={event => changeVersion(event.target.value)}>
        {versions.map(value => <option key={value.document_version_id} value={value.document_version_id}>{value.created_at} · {value.status}</option>)}
      </select></label>
      <button type="button" className="button" disabled={busy} onClick={() => void act(async signal => {
        const receipt = await requestLocation(projectId, item.link.id, target, version, signal)
        await waitCitationJob(receipt.run_id, signal)
        const location = await getLocation(projectId, item.link.id, target, version, signal)
        if (signal.aborted) return
        if (!location) throw new Error('没有可用相关位置')
        if (location.citation_link_id !== item.link.id || location.target_paper_id !== target ||
            location.target_document_version_id !== version) throw new Error('相关位置与当前引用或目标版本不匹配')
        setLocations(old => [...old.filter(value => value.target_document_version_id !== version), location])
      })}>查找相关位置</button>
    </div>}
    {visibleLocations.map(location => <div key={location.id} className="citation-reference__location">
      <strong>{locationLabels[location.location_kind]}</strong>
      {location.status !== 'ready' && <p>{locationStates[location.status]}</p>}
      {location.status === 'ready' && (location.evidence_refs ?? []).map(evidence => {
        const path = buildEvidenceReaderPath(evidence)
        return path ? <p key={evidence.evidence_id}><Link onClick={onBeforeLeave} to={path}>查看相关原文：{evidence.quote}</Link></p> : null
      })}
    </div>)}
    {reference && <details className="citation-reference__candidates">
      <summary>{target ? '检索其他候选' : '查看候选'}</summary>
      <form onSubmit={event => {
        event.preventDefault()
        void act(async signal => {
          const result = await searchMatches(projectId, reference.id, query.trim() || null, signal)
          if (!signal.aborted) setCandidates(result.items)
        })
      }}>
        <label>项目内检索<input className="input" aria-label="项目内检索" value={query} onChange={event => setQuery(event.target.value)} /></label>
        <button className="button" disabled={busy}>搜索项目文献</button>
      </form>
      {candidates?.length === 0 && <p>项目内未找到候选文献</p>}
      {candidates?.map(candidate => <div key={candidate.paper_id} className="citation-reference__candidate">
        <p>{[candidate.title, ...(candidate.authors ?? []), candidate.year].filter(Boolean).join(' · ')}</p>
        <p>{(candidate.reasons ?? []).join('；')} · {candidate.score}</p>
        <button type="button" className="button" disabled={busy} onClick={() => changeMatch('confirm', candidate.paper_id)}>确认匹配 {candidate.title}</button>
      </div>)}
    </details>}
    <details className="citation-reference__bibliography" open={bibliographyOpen}><summary>书目信息与纠正</summary>
      <p>{reference?.raw_text ?? '参考文献原文未提取'}</p>
      <dl>{Object.entries(referenceFields).map(([field, label]) => <div key={field}>
        <dt>{label}</dt><dd>{String(reference?.[field as keyof typeof referenceFields] ?? '') || '未提取'}</dd>
      </div>)}</dl>
      <p>映射：{item.link.mapping_status} · 项目匹配：{match?.match_status ?? '未匹配'}</p>
      {match && <details><summary>匹配依据</summary><pre>{JSON.stringify(match.match_evidence, null, 2)}</pre><p>{match.match_method}</p></details>}
      <div className="citation-reference__actions">
        {reference?.source_spans?.map((span, index) => <button key={index} type="button" className="button" onClick={() => void onLocate(span)}>查看参考文献原文 {index + 1}</button>)}
        <button type="button" className="button" onClick={() => setMappingOpen(true)}>纠正引用映射</button>
        {match && reference && <>
          <button type="button" className="button" disabled={busy} onClick={() => changeMatch('reject', target ?? null)}>拒绝匹配</button>
          <button type="button" className="button" disabled={busy} onClick={() => changeMatch('clear', null)}>清除匹配</button>
        </>}
      </div>
      {mappingOpen && <CitationMappingEditor parentSignal={parentSignal} projectId={projectId} source={source} link={item.link}
        onChanged={onChange} onClose={() => setMappingOpen(false)} />}
    </details>
  </article>
}
