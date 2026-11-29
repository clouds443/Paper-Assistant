import { ParseRevisionAction } from './ParseRevisionAction'
import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { Link, useParams, useLocation, useNavigate } from 'react-router-dom'
import { ReaderProjectContext } from '../../app/ReaderProjectContext'
import { getPaper, getPaperContent, getEvidence, paperFileUrl, artifactFileUrl, getPublication, type OcrPublication, type ContentView, type PaperView, type ParsedBlock, type EvidenceRef } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { buildEvidenceReaderPath } from '../../components/EvidenceLink/evidenceRoute'
import { resolveReadingSpan, resourceStatementSpan } from './readingQuote'
import { ReaderChatDock } from './ReaderChatDock'
import { LinkedReaderAnswer } from './LinkedReaderAnswer'
import { readReaderTurn, type SavedReaderTurn } from '../../api/readerTurns'
import { enclosingRegion, selectionExcerpt, type PdfRegionPick, type SourcePick } from './researchSelection'
import { AnalysisPanel, blockBBox } from './AnalysisPanel'
import { PdfViewer } from './PdfViewer'
import { citationPage, buildCitationIndex, type Mention, type Page } from '../../api/citations'
import { CitationPanel, waitCitationJob } from '../citations/CitationPanel'
import { BilingualPane } from './BilingualPane'
import { TranslationReviewEntry } from './TranslationReviews'
import { ScopedReadingTask } from './ScopedReadingTask'
import { OcrReaderTools, PageTextSearch } from './OcrReaderTools'
import { ExternalResourcesPanel } from './ExternalResourcesPanel'
import { FullReadProgress } from '../runs/FullReadProgress'
import { tableLocator } from '../../api/tableLocator'
import { TableEvidence } from '../../components/EvidenceLink/TableEvidence'
import './reader.css'

const documentKeys = ['version', 'version_id', 'page', 'block', 'evidence', 'publication', 'run'] as const

function documentLocation(params: URLSearchParams) {
  const query = new URLSearchParams()
  for (const key of documentKeys) {
    const value = params.get(key)
    if (value !== null) query.set(key, value)
  }
  return query.toString()
}

export function ReaderPage() {
  const { paperId } = useParams<{ paperId: string }>()
  const query = new URLSearchParams(useLocation().search)
  const key = JSON.stringify([paperId, query.has('run') ? documentLocation(query) : null])
  return <ReaderDocument key={key} paperId={paperId} />
}

function ReaderDocument({ paperId }: { paperId?: string }) {
  const setReaderProject = useContext(ReaderProjectContext)
  const location = useLocation()
  const navigate = useNavigate()
  const navigateRef=useRef(navigate);navigateRef.current=navigate
  const params = new URLSearchParams(location.search)
  const mode = params.get('mode') === 'compare' ? 'compare' : params.get('mode') === 'reading' ? 'reading' : 'original'
  const surfaceChoice = params.get('surface')
  const surface = surfaceChoice === 'assistant' || surfaceChoice === 'pdf' ? surfaceChoice
    : mode === 'reading' && !params.has('evidence') ? 'assistant' : 'pdf'
  const citationId = params.get('citation'), snapshotId = params.get('citation_snapshot')
  const documentSearch = documentLocation(params)
  const linkedRun = params.get('run')
  const [resourceVisit,setResourceVisit] = useState<{key:string;run:string}|null>(null)
  const resourceRun = params.get('resources') ?? (resourceVisit?.key===location.key ? resourceVisit.run : null)
  function selectResources(run:string|null) {
    if (!params.has('resources')) {
      setResourceVisit(run===null ? null : {key:location.key,run})
      return
    }
    const next=new URLSearchParams(location.search)
    if (run===null) next.delete('resources')
    else next.set('resources',run)
    navigate({pathname:location.pathname,search:next.toString()},{replace:true,state:location.state})
  }
  const [linkedAnswer, setLinkedAnswer] = useState<SavedReaderTurn | null>(null)
  const [citations,setCitations] = useState<Page|null>(null)
  const citationPageScope = useRef<string | null>(null)
  const [citationError,setCitationError] = useState<unknown>(null)
  const [citationRefresh,setCitationRefresh] = useState(0)
  const [indexing,setIndexing] = useState(false)
  const indexingRequest = useRef<AbortController|null>(null)
  const [paper, setPaper] = useState<PaperView | null>(null)
  const [content, setContent] = useState<ContentView | null>(null)
  const [versionId, setVersionId] = useState<string | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [pdfInfo, setPdfInfo] = useState<{ versionId: string | null; pages: number } | null>(null)
  const [activeBlock, setActiveBlock] = useState<ParsedBlock | null>(null)
  const [picked, setPicked] = useState<{scope: string; location: SourcePick | null} | null>(null)
  const [span, setSpan] = useState<{ start: number; end: number } | null>(null)
  const [readingTarget, setReadingTarget] = useState<{text: string; start: number; end: number} | null>(null)
  const readingHint = location.state?.readingQuote
  const resourceQuote = typeof location.state?.resourceQuote === 'string' ? location.state.resourceQuote : null
  const chatEvidence = location.state?.readerChatEvidence === true
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [focus, setFocus] = useState(false)
  const [width, setWidth] = useState(0)
  const [renderedZoom, setRenderedZoom] = useState<number | null>(null)
  const [zoom, setZoom] = useState(()=>Number(sessionStorage.getItem(`citation-reader:${paperId}:${documentSearch}:zoom`))||1)
  useEffect(()=>{ sessionStorage.setItem(`citation-reader:${paperId}:${documentSearch}:zoom`,String(zoom)) },[paperId,documentSearch,zoom])
  const [binding, setBinding] = useState<{ route: string; release: OcrPublication; bbox?: EvidenceRef['bbox'] } | null>(null)
  const [publicationFailure, setPublicationFailure] = useState<{ route: string; error: unknown } | null>(null)
  const [regionEvidence,setRegionEvidence] = useState<EvidenceRef|null>(null)
  const [evidenceRoute, setEvidenceRoute] = useState<string | null>(null)
  const scopedBinding = binding?.route === documentSearch ? binding : null
  const publication = scopedBinding?.release
  const publicationError = publicationFailure?.route === documentSearch ? publicationFailure : null
  const sourcePending = !publication && !publicationError && (params.has('evidence')
    ? evidenceRoute !== documentSearch : params.has('publication'))
  const [query, setQuery] = useState('')
  const [match, setMatch] = useState(0)
  const [matchCount, setMatchCount] = useState(0)
  const [publicationEvidenceError, setPublicationEvidenceError] = useState<unknown>(null)
  const [pageInput, setPageInput] = useState('1')
  const container = useRef<HTMLDivElement>(null)
  const pending = useRef<AbortController | null>(null)
  const version = paper?.versions.find(item => item.document_version_id === versionId) ?? null
  const sourceUrl = publication && paper ? artifactFileUrl(paper.project_id, publication.pdf_artifact_id)
    : version ? paperFileUrl(paperId!, version.document_version_id) : null
  const total = version?.page_count ?? content?.page_count ?? (pdfInfo?.versionId === versionId ? pdfInfo?.pages : null)
  const dual = width >= 916 && !focus
  const documentInfo = useCallback(({ pages }: { pages: number }) => setPdfInfo({ versionId, pages }), [versionId])

  useEffect(() => {
    indexingRequest.current?.abort()
    indexingRequest.current = null
    setIndexing(false)
    setCitationError(null)
    return () => indexingRequest.current?.abort()
  }, [paperId, versionId])

  useEffect(() => {
    if (!paperId) return
    const controller = new AbortController()
    getPaper(paperId, controller.signal).then(result => {
      if (!controller.signal.aborted) {
        if (result.paper_id !== paperId) throw new Error('来源论文不匹配')
        setPaper(result)
      }
    }).catch(caught => { if (!controller.signal.aborted) setError(caught) }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [paperId])
  useEffect(() => {
    if (paper) setReaderProject({ paperId: paper.paper_id, projectId: paper.project_id })
    return () => setReaderProject(null)
  }, [paper, setReaderProject])
  useEffect(() => {
    const node = container.current
    if (!node) return
    const measure = () => setWidth(node.getBoundingClientRect().width)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure); observer.observe(node)
    return () => observer.disconnect()
  }, [loading])
  useEffect(() => setPageInput(String(pageIndex + 1)), [pageIndex])

  // Each URL navigation owns one cancellable chain. IDs remain opaque; pages and
  // versions are verified against server metadata before any content is committed.
  useEffect(() => {
    if (!paper || !paperId) return
    const controller = new AbortController()
    pending.current?.abort(); pending.current = controller
    setActiveBlock(null); setSpan(null); setReadingTarget(null); setContent(null); setError(null)
    setRegionEvidence(null); setBinding(null); setPublicationFailure(null); setEvidenceRoute(null); setPublicationEvidenceError(null)
    setQuery(''); setMatch(0); setMatchCount(0)
    const signal = controller.signal
    const params = new URLSearchParams(documentSearch)
    let resolvingPublication = params.has('publication') && !params.has('run')
    async function resolveLocation() {
      const runId = params.get('run')
      let saved: SavedReaderTurn | null = null
      if (runId !== null) {
        const pinnedVersion = params.get('version')
        if (!runId || !pinnedVersion) throw new Error('阅读回答链接缺少原任务或文档版本。')
        if (['publication','evidence','page','block','version_id'].some(key => params.has(key))) {
          throw new Error('阅读回答链接包含冲突的来源位置。')
        }
        saved = await readReaderTurn(paper!.project_id, paperId!, pinnedVersion, runId, signal)
        if (signal.aborted) return
      }
      let locator: EvidenceRef | null = null
      if (params.has('evidence')) {
        locator = await getEvidence(params.get('evidence')!, signal)
        if (signal.aborted) return
        if (!buildEvidenceReaderPath(locator)) throw new Error('该证据没有全文定位，无法跳转 PDF')
        if (locator.evidence_id !== params.get('evidence')) throw new Error('证据与请求不匹配')
        if (locator.source_id !== paper!.paper_id) {
          const source = await getPaper(locator.source_id, signal)
          if (signal.aborted) return
          if (source.paper_id !== locator.source_id) throw new Error('来源论文不匹配')
          if (source.project_id !== paper!.project_id) throw new Error('来源论文不属于当前项目')
          navigateRef.current(buildEvidenceReaderPath(locator)!)
          return
        }
      }
      const manifestId = locator ? locator.publication_id : params.get('publication')
      resolvingPublication = Boolean(manifestId || locator?.revision_artifact_id || (!locator && params.has('publication')))
      const explicitVersion = locator?.document_version_id ?? params.get('version') ?? params.get('version_id')
      if (resolvingPublication && !manifestId) throw new Error('缺少 OCR 发布清单')
      const release = manifestId ? await getPublication(paperId!, manifestId, explicitVersion, signal) : null
      if (signal.aborted) return
      if (release && (release.manifest_artifact_id !== manifestId || release.paper_id !== paperId ||
        (explicitVersion != null && release.document_version_id !== explicitVersion) ||
        (locator && (locator.revision_artifact_id !== release.revision_artifact_id || !locator.bbox)))) {
        throw new Error('OCR 发布与当前论文版本或证据修订不匹配')
      }
      const requestedVersion = release?.document_version_id ?? explicitVersion
      const selected = requestedVersion == null ? paper!.versions[0] : paper!.versions.find(item => item.document_version_id === requestedVersion)
      if (!selected) { setVersionId(null); if (requestedVersion != null) throw new Error('指定版本不可用'); return }
      if (selected.paper_id !== paperId || ['deleted', 'failed'].includes(selected.status)) { setVersionId(null); throw new Error('指定版本不可用') }
      if (release && release.source_sha256 !== selected.sha256) throw new Error('OCR 发布与原文摘要不匹配')
      setVersionId(selected.document_version_id)
      const rawPage = params.get('page')
      if (!locator && !params.has('block') && rawPage !== null && !/^\d+$/.test(rawPage)) {
        setPageIndex(0); throw new Error('页码无效，请输入范围内的整数页码')
      }
      let target = saved?.page_index ?? locator?.page_index ?? (params.has('block') ? 0 : rawPage === null ? 0 : Number(rawPage) - 1)
      if (!Number.isInteger(target) || target < 0 || (selected.page_count != null && target >= selected.page_count)) {
        setPageIndex(0); throw new Error('页码无效，请输入范围内的整数页码')
      }
      setPageIndex(target)
      if (saved) setLinkedAnswer(saved)
      if (release) {
        setBinding({ route: documentSearch, release, bbox: locator?.bbox })
        if (locator) setEvidenceRoute(documentSearch)
        return
      }
      if (['uploaded', 'parsing'].includes(selected.status)) return
      const read = async (page: number) => {
        const result = await getPaperContent(paperId!, page, signal, selected.document_version_id)
        if (result.paper_id !== paperId || result.document_version_id !== selected.document_version_id || result.page_index !== page) throw new Error('论文内容与请求的版本或页码不匹配')
        if (result.page_count != null && page >= result.page_count) throw new Error('页码无效，请输入范围内的整数页码')
        return result
      }
      let result = await read(target)
      if (signal.aborted) return
      const blockId = locator?.block_id ?? params.get('block')
      if (blockId && !locator) {
        const page = result.pages.find(item => item.block_ids?.includes(blockId))
        if (!page) throw new Error('指定原文块不可用')
        if (page.page_index !== target) { target = page.page_index; result = await read(target); if (signal.aborted) return }
      }
      const block = blockId ? result.blocks.find(item => item.block_id === blockId && item.page_index === target) : null
      if (blockId && !block) throw new Error('指定原文块不可用')
      if (locator?.start_char != null && locator.end_char != null && block) {
        const chars = Array.from(block.text)
        if (locator.start_char < 0 || locator.end_char <= locator.start_char || locator.end_char > chars.length || chars.slice(locator.start_char, locator.end_char).join('') !== locator.quote) throw new Error('证据片段与当前版本原文不匹配')
        const exact = resolveReadingSpan(block.text, locator, readingHint)
        const verifiedSpan = exact ?? { start: locator.start_char, end: locator.end_char }
        setSpan(verifiedSpan)
        if (!tableLocator(locator) && !locator.equation_locator && (exact || chatEvidence)) setReadingTarget({ text: block.text, ...verifiedSpan })
      }
      if (locator) {setEvidenceRoute(documentSearch);if (tableLocator(locator) || locator.equation_locator) setRegionEvidence(locator)}
      setPageIndex(target); setContent(result); setActiveBlock(block ?? null)
      if (resourceQuote && !locator && !blockId) {
        const matches = result.blocks.map(source => ({source, span:resourceStatementSpan(source.text, resourceQuote)}))
          .filter(m => m.span !== null)
        if (matches.length === 1 && matches[0].span) {
          const {source, span:found} = matches[0]
          setActiveBlock(source); setSpan(found); setReadingTarget({text:source.text, ...found!})
        }
      }
    }
    void resolveLocation().catch(caught => {
      if (signal.aborted) return
      if (resolvingPublication) setPublicationFailure({ route: documentSearch, error: caught })
      else { setError(caught) }
    })
    return () => controller.abort()
  }, [paper, paperId, documentSearch, readingHint, chatEvidence, resourceQuote])

  useEffect(() => {
    const scope = JSON.stringify([paper?.project_id, paperId, versionId, pageIndex, citationRefresh])
    const samePage = citationPageScope.current === scope
    citationPageScope.current = scope
    // When opening or closing a detail on the same page, keep its marker DOM
    // mounted during revalidation so returning focus survives the request.
    setCitations(current => samePage && (!snapshotId || current?.snapshot_id === snapshotId) ? current : null)
    setCitationError(null)
    if (!paper || !versionId || !paperId) return
    const abort = new AbortController()
    void (async () => {
      let cursor: string | null = null
      let pinnedSnapshot = snapshotId
      const mentions: Mention[] = []
      do {
        const result = await citationPage(paper.project_id, paperId, versionId, pageIndex, pinnedSnapshot, abort.signal, cursor)
        if (abort.signal.aborted) return
        pinnedSnapshot = result.snapshot_id ?? pinnedSnapshot
        mentions.push(...(result.mentions ?? []))
        cursor = result.next_cursor ?? null
        setCitations({ ...result, mentions: [...mentions] })
      } while (cursor)
    })().catch(error => {
      if (!abort.signal.aborted) {
        setCitations(null)
        setCitationError(error)
      }
    })
    return () => abort.abort()
  }, [paper, paperId, versionId, pageIndex, snapshotId, citationRefresh])
  function openCitation(mention:Mention){const query=new URLSearchParams(location.search);query.set('citation',mention.id);query.set('citation_snapshot',mention.snapshot_id);navigate({pathname:location.pathname,search:`?${query}`},{replace:true,state:location.state})}
  function preserveSource(){
    if(!versionId)return
    const query=new URLSearchParams(location.search);query.set('version',versionId);query.set('page',String(pageIndex+1));query.delete('version_id')
    const saved=new URLSearchParams();for(const key of documentKeys){const value=query.get(key);if(value!==null)saved.set(key,value)}
    const from=`citation-reader:${paperId}:${documentSearch}`,to=`citation-reader:${paperId}:${saved}`
    sessionStorage.setItem(to + ':zoom', String(zoom))
    for (const axis of [':scroll', ':scrollX']) sessionStorage.setItem(to + axis, sessionStorage.getItem(from + axis) ?? '0')
    navigate({pathname:location.pathname,search:`?${query}`},{replace:true,state:location.state})
  }
  function closeCitation(){const query=new URLSearchParams(location.search);query.delete('citation');query.delete('citation_snapshot');navigate({pathname:location.pathname,search:`?${query}`},{replace:true,state:location.state})}
  async function indexCitations() {
    if (!paper || !versionId || !paperId || indexingRequest.current) return
    const abort = new AbortController()
    indexingRequest.current = abort
    const current = () => !abort.signal.aborted && indexingRequest.current === abort
    setIndexing(true); setCitationError(null)
    try {
      const job = await buildCitationIndex(paper.project_id, paperId, versionId, abort.signal)
      if (!current()) return
      await waitCitationJob(job.run_id, abort.signal)
      if (current()) setCitationRefresh(n => n+1)
    } catch (caught) {
      if (current()) setCitationError(caught)
    } finally {
      if (current()) { setIndexing(false); indexingRequest.current = null }
    }
  }
  function pageQuery(page: number, selectedVersion: string) {
    const query = new URLSearchParams({ version: selectedVersion, page: String(page + 1) })
    if (mode !== 'original') query.set('mode',mode)
    if (surfaceChoice === 'assistant' || surfaceChoice === 'pdf') query.set('surface', surfaceChoice)
    if (selectedVersion === versionId && params.get('fullRead')) query.set('fullRead',params.get('fullRead')!)
    if (selectedVersion === versionId && params.get('translation')) query.set('translation',params.get('translation')!)
    if (selectedVersion === versionId && publication) query.set('publication', publication.manifest_artifact_id)
    return query
  }
  function manualNavigation(page: number, selectedVersion = versionId) {
    pending.current?.abort(); setPicked(null); setActiveBlock(null); setSpan(null); setContent(null); setError(null)
    if (selectedVersion) navigate({ pathname: location.pathname, search: `?${pageQuery(page, selectedVersion)}` })
  }
  function openOriginal() {
    const query = new URLSearchParams()
    if (versionId) { query.set('version', versionId); query.set('page', String(pageIndex + 1)) }
    navigate({ pathname: location.pathname, search: query.toString() })
  }
  function jump() {
    if (!/^\d+$/.test(pageInput) || !total || Number(pageInput) < 1 || Number(pageInput) > total) { setError(new Error('页码无效，请输入范围内的整数页码')); return }
    manualNavigation(Number(pageInput) - 1)
  }
  function setSurface(value: 'pdf' | 'assistant') {
    const query = new URLSearchParams(location.search)
    query.set('surface', value)
    navigate({ pathname: location.pathname, search: query.toString() }, { replace: true, state: location.state })
  }
  function selectMode(value: 'original' | 'compare' | 'reading') {
    if (value === mode) {
      if (value === 'reading') {
        setFocus(false)
        if (surface !== 'assistant') setSurface('assistant')
      }
      return
    }
    const query = new URLSearchParams(location.search)
    query.set('mode', value)
    query.delete('surface')
    if (value === 'reading' && query.has('evidence')) query.set('surface', 'assistant')
    if (value === 'reading') setFocus(false)
    navigate({ pathname: location.pathname, search: query.toString() })
  }
  function focusBlock(block: ParsedBlock) {
    pending.current?.abort(); setPicked(null); setActiveBlock(block); setSpan(null); setSurface('pdf')
  }
  function locateEvidence(evidence: EvidenceRef, fromChat = false) {
    const path = buildEvidenceReaderPath(evidence)
    if (path) {
      pending.current?.abort(); setActiveBlock(null); setSpan(null)
      navigate(path, {state:fromChat ? {readerChatEvidence:true, linkedAnswerEvidence:!!linkedAnswer,tableEvidenceReturn:!!tableLocator(evidence), equationEvidenceReturn:!!evidence.equation_locator} : null})
    }
  }
  const historyDetails = linkedRun && <Link className="button" to={
    (paper ? '/projects/' + encodeURIComponent(paper.project_id) : '') + '/runs/' + encodeURIComponent(linkedRun)
  }>查看任务详情</Link>
  if (error && !paper) return <><ErrorPanel error={error} title="无法打开论文" />{historyDetails}</>
  if (loading && !paper) return <p className="hint">正在加载论文…</p>
  if (!paperId) return <p className="hint">缺少论文 id</p>
  const statusLabel = version ? ({ parsed: '可阅读', partial: '部分解析', needs_ocr: '需要 OCR',
    uploaded: '已上传', parsing: '解析中', ready: '可阅读', indexing: '索引中',
    failed: '解析失败', deleted: '已删除' } as Record<string, string>)[version.status] ?? version.status : ''
  const showPdf = focus || dual || surface === 'pdf'
  const showAssistant = !focus && (dual || surface === 'assistant')
  const scopeAt = (search: string, page: number) => JSON.stringify([search, versionId, page, mode, params.get('translation')])
  const researchScope = scopeAt(documentSearch, pageIndex)
  const currentContent = content?.document_version_id === versionId && content?.page_index === pageIndex ? content : null
  const activeSource = activeBlock && currentContent ? {page_index:pageIndex, block_id:activeBlock.block_id,
    source_bbox:blockBBox(activeBlock), selected_text:selectionExcerpt(span
      ? Array.from(activeBlock.text).slice(span.start, span.end).join('') : activeBlock.text)} : null
  const currentPick = (picked?.scope === researchScope ? picked.location : activeSource) ?? {page_index:pageIndex}
  const needsSourcePick = picked?.scope === researchScope && picked.location === null
  function setResearchPick(pick: SourcePick | null, followingAnchor = false) {
    if (!pick) {
      setPicked({scope:researchScope, location:null})
      return
    }
    // Alignment IDs can be editorial IDs. Only parsed IDs on this version and page
    // are valid block references for the Agent. A verified source box can stand alone.
    const {block_id, ...location} = pick
    const block = currentContent?.blocks.find(b => b.page_index === pick.page_index && b.block_id === block_id)
    const scope = followingAnchor && versionId && pageIndex !== pick.page_index
      ? scopeAt(documentLocation(pageQuery(pick.page_index, versionId)), pick.page_index) : researchScope
    setPicked({scope, location:block ? {...location, block_id:block.block_id} : location})
  }
  function pickOriginal(pick: PdfRegionPick) {
    const blocks = currentContent?.blocks.filter(b => b.page_index === pageIndex) ?? []
    const block = enclosingRegion(blocks, pick.box, blockBBox)
    if (!pick.text && !block) return
    setResearchPick({page_index:pageIndex, source_bbox:pick.text ? pick.box : blockBBox(block!),
      ...(block && {block_id:block.block_id}), ...(pick.text && {selected_text:pick.text})})
  }
  return <div className="page reader-page">
    <header className="page__header"><div><h1>{paper?.title ?? '论文阅读'}</h1><p className="hint">{version ? `${statusLabel} · ${total ?? '—'} 页` : '尚无可用版本'}</p>
      {version ? <details className="tech-details"><summary>技术详情</summary><p className="hint">解析版本 {version.document_version_id}</p></details> : null}
    </div><div className="reader-heading-actions">
      {paper && version && <button className="button" type="button" aria-haspopup="dialog"
        onClick={()=>selectResources('')}>查找代码与复现资料</button>}
      {(location.state?.tableEvidenceReturn || location.state?.equationEvidenceReturn) && <button type="button" className="button" onClick={()=>navigate(-1)}>返回原轮次</button>}
      {!location.state?.tableEvidenceReturn && !location.state?.equationEvidenceReturn && location.state?.linkedAnswerEvidence === true && <button type="button" className="button" onClick={() => navigate(-1)}>返回回答</button>}
      {paper && <Link className="button" to={`/projects/${encodeURIComponent(paper.project_id)}/citations?${new URLSearchParams({ paper: paper.paper_id, depth: '1', view: 'network' })}`}
        onClick={event => { if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) preserveSource() }}>
        查看引用网络
      </Link>}
      {mode !== 'compare' && <button type="button" className="button" aria-pressed={focus} onClick={() => setFocus(value => !value)}>{focus ? '退出专注' : '专注阅读'}</button>}
    </div></header>
    {paper && version && resourceRun!==null && (!params.get('version') || params.get('version')===version.document_version_id) &&
      <ExternalResourcesPanel key={JSON.stringify([paper.project_id,paper.paper_id,version.document_version_id])}
        scope={{project:paper.project_id,paper:paper.paper_id,version:version.document_version_id}}
        selectedRun={resourceRun || null} onAccepted={selectResources} onClose={()=>selectResources(null)}/>}
    {mode === 'compare' && paper && version && version.parser_version && version.parser_version !== '1.1.6' &&
      <ParseRevisionAction key={paperId + version.document_version_id}
        project={paper.project_id} paper={paperId} version={version.document_version_id}
        onReady={async id => {
          const updated = await getPaper(paperId)
          if (updated.paper_id !== paperId || !updated.versions.some(item => item.document_version_id === id))
            throw new Error('新解析版本暂不可用，请重试')
          setPaper(updated)
          manualNavigation(0, id)
        }}/>}
    <nav className="reader-tabs reader-modes" aria-label="阅读模式">{(['original','compare','reading'] as const).map(value => <button type="button" key={value} aria-pressed={mode===value} onClick={() => selectMode(value)}>{({original:'原文',compare:'中英对照',reading:'精读'})[value]}</button>)}</nav>
    {mode !== 'compare' && paper && versionId && <TranslationReviewEntry project={paper.project_id} paper={paper.paper_id}
      version={versionId} pinned={params.get('translation')}/>}
    <div className="reader-toolbar" aria-label="阅读控制">
      <label>版本 <select className="input" aria-label="文档版本" value={versionId ?? ''} onChange={event => manualNavigation(0, event.target.value)}><option value="" disabled>选择版本</option>{paper?.versions.map((item, index) => <option key={item.document_version_id} value={item.document_version_id} disabled={['deleted', 'failed'].includes(item.status)}>{index === 0 ? '最新版本' : `历史版本 ${paper.versions.length - index}`} · {item.created_at.slice(0, 10)}</option>)}</select></label>
      <div className="row"><button className="button" type="button" onClick={() => manualNavigation(pageIndex - 1)} disabled={!version || pageIndex <= 0}>上一页</button>
        <form className="reader-jump" onSubmit={event => { event.preventDefault(); jump() }}><label className="sr-only" htmlFor="reader-page-input">跳转页码</label><input id="reader-page-input" className="input" inputMode="numeric" value={pageInput} onChange={event => setPageInput(event.target.value)} /><span aria-live="polite">/ {total ?? '—'} 页</span><button className="button" type="submit" disabled={!version}>跳转</button></form>
        <button className="button" type="button" onClick={() => manualNavigation(pageIndex + 1)} disabled={!version || !total || pageIndex + 1 >= total}>下一页</button></div>
      <div className="row"><button className="button" type="button" aria-label="缩小" onClick={() => setZoom(value => Math.max(0.5, value - 0.25))} disabled={zoom <= 0.5}>−</button><output aria-label="缩放比例" aria-busy={mode === 'compare' && renderedZoom !== zoom}>{mode === 'compare' && renderedZoom === null ? '…' : Math.round((mode === 'compare' ? renderedZoom ?? zoom : zoom) * 100) + '%'}</output><button className="button" type="button" aria-label="放大" onClick={() => setZoom(value => Math.min(2, value + 0.25))} disabled={zoom >= 2}>＋</button><button className="button" type="button" onClick={() => setZoom(1)}>{mode === 'compare' ? '适合栏宽' : '适合宽度'}</button></div>
    </div>
    {mode === 'reading' && paper && version && <FullReadProgress key={JSON.stringify([paperId,versionId,params.get('fullRead')])} project={paper.project_id} paper={paperId} version={version.document_version_id} run={params.get('fullRead') ?? undefined}/>}
    {publicationError && <><ErrorPanel error={publicationError.error} title="无法打开 OCR 发布" /><button type="button" className="button" onClick={openOriginal}>查看原始 PDF</button></>}
    {sourcePending && !error && <p role="status">正在解析论文来源…</p>}
    {error ? <><ErrorPanel error={error} title={linkedRun !== null ? '无法打开阅读回答' : '无法读取论文内容'} />
      {historyDetails}
    </> : null}
    {linkedRun !== null && !linkedAnswer && !error && <p role="status">正在查找历史回答…</p>}
    {citationError?<ErrorPanel error={citationError} title="引用索引不可用"/>:null}
    {mode !== 'compare' && (citations?.snapshot_status==='unsupported'?<p role="status">引用识别暂不可用：此 PDF 无可提取文本，需先进行 OCR。原文仍可阅读。</p>:citations&&citations.snapshot_status!=='ready'?<p role="status">引用索引：{citations.snapshot_status} {(citations.diagnostics??[]).join('；')}<button className="button" disabled={indexing} onClick={()=>void indexCitations()}>{indexing?'正在建立引用索引…':'建立引用索引'}</button></p>:null)}
    {citationId&&paper?<CitationPanel key={citationId} projectId={paper.project_id} mentionId={citationId} snapshotId={snapshotId} expectedPaperId={paperId} expectedVersionId={versionId??undefined} onClose={closeCitation} onBeforeLeave={preserveSource}/>:null}
    {mode !== 'compare' && !dual && !focus ? <div role="tablist" aria-label="阅读区域" className="reader-tabs"><button type="button" role="tab" aria-selected={surface === 'pdf'} onClick={() => setSurface('pdf')}>原文</button><button type="button" role="tab" aria-selected={surface === 'assistant'} onClick={() => setSurface('assistant')}>{mode === 'reading' ? '本页精读' : '结构化原文'}</button></div> : null}
    <div ref={container} className={`reader ${dual && mode !== 'compare' ? 'reader--dual' : 'reader--single'}`} data-layout={dual && mode !== 'compare' ? 'dual' : 'single'}>
      {!sourcePending && !publicationError && (mode === 'compare' && paper && versionId && sourceUrl ? <BilingualPane key={`${sourceUrl}:${params.get('translation')}`} project={paper.project_id} paper={paperId} version={versionId} sourceUrl={sourceUrl} sourcePage={pageIndex} changePage={manualNavigation} zoom={zoom} onRenderedZoom={setRenderedZoom} pinned={params.get('translation')} onResearchPick={setResearchPick}/> : <>
      <div className="reader__pdf" hidden={!showPdf}>
        {sourceUrl && !publication && <div className="row reader-page-search">
          <PageTextSearch label="搜索本页原文" search={query} setSearch={value => { setQuery(value); setMatch(0) }}
            match={match} count={matchCount} setMatch={setMatch} />
        </div>}
        {publication && sourceUrl && <OcrReaderTools key={documentSearch} publication={publication} downloadUrl={sourceUrl} pageIndex={pageIndex}
          search={query} setSearch={value => { setQuery(value); setMatch(0) }} match={match} count={matchCount} setMatch={setMatch}
          onOriginal={openOriginal} onEvidence={locateEvidence} onError={setPublicationEvidenceError} />}
        {publicationEvidenceError != null && <ErrorPanel error={publicationEvidenceError} title="无法定位 OCR 证据" />}
        {tableLocator(regionEvidence) && regionEvidence && <TableEvidence evidence={regionEvidence}/>}
        {regionEvidence?.equation_locator && <p className="hint">第 {pageIndex + 1} 页 · 式（{regionEvidence.equation_locator.label}）</p>}
        {sourceUrl ? <PdfViewer key={sourceUrl} fileUrl={sourceUrl} pageIndex={pageIndex} locationVisit={regionEvidence ? location.key : undefined} highlight={regionEvidence ? (tableLocator(regionEvidence)?.precision === 'page' ? null : regionEvidence.bbox) : scopedBinding?.bbox ?? (activeBlock ? blockBBox(activeBlock) : null)}
          onRegionPick={pickOriginal}
          readingTarget={readingTarget} scrollToHighlight={Boolean(scopedBinding?.bbox || params.has('evidence') || resourceQuote)} searchQuery={query} activeMatch={match} onMatchCount={setMatchCount}
          ocrRegions={publication?.revision.pages.find(page => page.page_index === pageIndex)?.ocr_regions}
          pageGeometry={content?.pages.find(page => page.page_index === pageIndex)} zoom={zoom} citations={citations?.mentions??[]} onCitation={openCitation} activeCitationId={citationId} positionKey={`citation-reader:${paperId}:${documentSearch}`} onDocumentInfo={documentInfo} /> : <p className="hint">当前文档版本不可用</p>}
      </div>
      <aside className="reader__assistant" hidden={!showAssistant} aria-label="研究助手">
        {mode === 'reading' && paper && versionId ? <>
          <ScopedReadingTask key={`${paperId}:${versionId}:${pageIndex}`} project={paper.project_id} paper={paperId} version={versionId} page={pageIndex}/>
          <Link className="button" to={`/projects/${encodeURIComponent(paper.project_id)}/runs/new?${new URLSearchParams({paper:paperId,version:versionId})}`}
            onClick={event => { if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) preserveSource() }}>更多任务</Link>
        </> : <div className="reader__analysis"><AnalysisPanel content={content} activeBlockId={activeBlock?.block_id ?? null} activeSpan={span} onSelectBlock={focusBlock} mentions={citations?.mentions??[]} onCitation={openCitation} /></div>}
      </aside>
      </>)}
    </div>
    {needsSourcePick && <p role="status">这段译文无法定位到唯一的原文页，请在原文中重新选择。</p>}
    {linkedAnswer && <LinkedReaderAnswer key={linkedAnswer.run_id} saved={linkedAnswer} onEvidence={ref => locateEvidence(ref, true)}/>}
    {linkedRun === null && !location.state?.linkedAnswerEvidence && paper && version && <ReaderChatDock key={version.document_version_id} project={paper.project_id}
      context={{paper_id:paperId,document_version_id:version.document_version_id,...currentPick}}
      available={Boolean(currentContent || publication) && !needsSourcePick && !sourcePending && !publicationError && !error}
      evidenceVisit={location.state?.readerChatEvidence ? location.key : undefined}
      onClearPick={() => setResearchPick({page_index:pageIndex})} onEvidence={ref => locateEvidence(ref, true)}/>}
  </div>
}
