import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type * as pdfjs from 'pdfjs-dist'
import { useLocation } from 'react-router-dom'
import { PdfViewer } from './PdfViewer'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { loadComparison, sourceBoxes } from './translationArtifacts'
import { ScopedReadingTask } from './ScopedReadingTask'
import { TranslationReviews, useSelectedTranslationReview } from './TranslationReviews'
import { searchDocument, type DocumentHit } from './textSearch'
import { enclosingRegion, type PdfRegionPick, type SourcePick } from './researchSelection'
import { correspondingY, paragraphLandmarks, type ScrollPoint, type ScrollReceiver } from './linkedScroll'

type Comparison = Awaited<ReturnType<typeof loadComparison>>
type Published = NonNullable<Comparison['pair']>
type SearchTarget = 'source' | 'target'

interface PaneContext {
  project: string; paper: string; version: string
  sourceUrl: string; sourcePage: number; changePage: (page: number) => void
  zoom: number; onRenderedZoom: (zoom: number) => void; pinned: string | null
  onResearchPick?: (pick: SourcePick | null, followingAnchor?: boolean) => void
}

/** Loads the published translation and owns the loading/empty branches. */
export function BilingualPane(props: PaneContext) {
  const { project, paper, version, sourceUrl, sourcePage, pinned } = props
  const [result, setResult] = useState<Comparison>()
  const [error, setError] = useState<unknown>()
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision(n => n + 1), [])
  useEffect(() => {
    const abort = new AbortController()
    setError(undefined)
    void loadComparison(project, paper, version, abort.signal, pinned)
      .then(value => { if (!abort.signal.aborted) setResult(value) })
      .catch(caught => { if (!abort.signal.aborted) setError(caught) })
    return () => abort.abort()
  }, [project, paper, version, pinned, revision])
  if (error && !result) return <ErrorPanel error={error} title="读取中文译本失败" onRetry={refresh}/>
  if (result === undefined) return <p role="status">正在查找当前版本的中文译本…</p>
  if (!result.pair) return <section aria-label="准备中英对照">
    <ScopedReadingTask project={project} paper={paper} version={version} page={sourcePage}
      translation checkpoint={result.checkpoint} onTranslationFinished={refresh}/>
    {error ? <ErrorPanel error={error} title="检查已发布译本失败" onRetry={refresh}/> : null}
    <button type="button" className="button" onClick={refresh}>检查已发布译本</button>
    <h2>原文 · 第 {sourcePage + 1} 页</h2>
    <PdfViewer fileUrl={sourceUrl} pageIndex={sourcePage} zoom={props.zoom} onRenderedZoom={props.onRenderedZoom}
      onRegionPick={pick => { if (pick.text) props.onResearchPick?.({page_index:sourcePage, source_bbox:pick.box, selected_text:pick.text}) }}/>
  </section>
  return <BilingualView {...props} result={result.pair}/>
}

/** The published pair plus in-page search, copy and linked navigation. */
function BilingualView({ result, project, sourceUrl, sourcePage, changePage, zoom, onRenderedZoom, onResearchPick }: PaneContext & { result: Published }) {
  const [linked, setLinked] = useState(true)
  const [language, setLanguage] = useState<SearchTarget | 'split'>('split')
  const [target, setTarget] = useState(0)
  const [selected, setSelected] = useState<number | null>(null)
  const [anchorVisit, setAnchorVisit] = useState({side:'source' as SearchTarget, visit:0})
  const sourceViewport = useRef<ScrollReceiver>(null)
  const targetViewport = useRef<ScrollReceiver>(null)
  const [query, setQuery] = useState('')
  const [searchTarget, setSearchTarget] = useState<SearchTarget>('target')
  const [resultSet, setResultSet] = useState<{ term: string; kind: SearchTarget; hits: DocumentHit[]; failed?: boolean } | null>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const [hitIndex, setHitIndex] = useState(0)
  const [searchVisit, setSearchVisit] = useState(0)
  const appliedSearchVisit = useRef<number | null>(null)
  const [copyNote, setCopyNote] = useState('')
  const sourcePositions = useRef(new Map<number, { left: number; top: number }>())
  const targetPositions = useRef(new Map<number, { left: number; top: number }>())
  const searchDocs = useRef(new Map<string, pdfjs.PDFDocumentLoadingTask>())
  const { mapping, url } = result
  const location = useLocation()
  const review = useSelectedTranslationReview(result.item, project)
  const [reviewVisit, setReviewVisit] = useState<string | null>(null)
  const reviewing = review && reviewVisit === location.key
  const requestedTarget = review?.targets[0]
  const reviewTarget = requestedTarget && mapping.pages.some(page =>
    page.translated_page_index === requestedTarget.page_index &&
    (!review.source || page.source_page_index === review.source.page_index ||
      mapping.anchors.some(a => a.role === 'publication_note' && a.block_id === review.block_id &&
        a.source_page_index === review.source?.page_index && a.translated_page_index === page.translated_page_index))) ? requestedTarget : null
  useEffect(() => {
    if (!review) return
    setQuery('')
    setLanguage('split')
    setSelected(null)
    setReviewVisit(location.key)
    if (reviewTarget) setTarget(reviewTarget.page_index)
  }, [review, reviewTarget, location.key])
  const pair = mapping.pages.find(p => p.translated_page_index === target)
  const chosen = selected === null ? undefined : mapping.anchors[selected]
  const atSelectedPair = chosen && sourceBoxes(chosen,sourcePage).length > 0 && chosen.translated_page_index === target
  const shown = linked && !reviewing && !atSelectedPair && pair?.source_page_index !== sourcePage
    ? mapping.pages.find(p => p.source_page_index === sourcePage) : pair
  const translatedPage = shown?.translated_page_index
  const landmarks = useMemo(() => paragraphLandmarks(mapping.anchors, sourcePage, translatedPage),
    [mapping.anchors, sourcePage, translatedPage])
  function followViewport(side: SearchTarget, position: ScrollPoint) {
    const y = correspondingY(landmarks, side, position.y)
    const peer = side === 'source' ? targetViewport : sourceViewport
    if (y !== undefined) peer.current?.({y, fraction:position.fraction})
  }
  function pickRegion(side: SearchTarget, pick: PdfRegionPick) {
    if (!onResearchPick) return
    const sourceHit = side === 'source' ? enclosingRegion(sourceAnchors,pick.box,a => a.box) : undefined
    const anchorId = pick.anchorId ?? sourceHit?.id
    const anchor = anchorId !== undefined ? mapping.anchors[Number(anchorId)]
      : side === 'target' ? enclosingRegion(mapping.anchors.filter(a => a.translated_page_index === translatedPage),
        pick.box, a => a.translated_bbox) : undefined
    if (anchor && (side === 'source' ? !sourceBoxes(anchor,sourcePage).length : anchor.translated_page_index !== translatedPage)) return
    if (side === 'target' && !anchor &&
        (!shown || shown.endnote_source_pages?.some(page => page !== shown.source_page_index))) {
      onResearchPick(null)
      return
    }
    const original = side === 'source' ? sourcePage : anchor?.source_page_index ?? shown?.source_page_index
    if (original === undefined || (side === 'source' && !anchor && !pick.text)) return
    // A translated selection outside any verified anchor has no precise original rectangle.
    const box = side === 'source' ? (pick.text ? pick.box : sourceHit?.box) : anchor?.source_bbox
    // A merged paragraph uses the first parsed ID as a display key. Sending
    // that ID to the researcher would restrict retrieval to just its first line.
    const blockId = anchor && (anchor.source_parts?.length ?? 0) <= 1 ? anchor.block_id : undefined
    onResearchPick({page_index:original, ...(blockId && {block_id:blockId}), ...(box && {source_bbox:box}),
      ...(side === 'source' && pick.text && {selected_text:pick.text})}, linked && pick.anchorId !== undefined)
  }
  const sourceLocation = reviewing && review.source?.page_index === sourcePage ? review.source : null
  const targetLocation = reviewing && reviewTarget?.page_index === translatedPage ? reviewTarget : null
  const sourceMissing = Boolean(reviewing && !review.source)
  const targetMissing = Boolean(reviewing && !reviewTarget)
  const term = query.trim()
  const currentResults = resultSet?.kind === searchTarget && resultSet.term === term ? resultSet : null
  const hits = currentResults?.hits ?? []
  const searchUrl = searchTarget === 'source' ? sourceUrl : url
  useEffect(() => {
    // Search documents are separate proxies: the viewers own theirs. Drop them on
    // unmount or when either PDF changes.
    const docs = searchDocs.current
    return () => {
      for (const task of docs.values()) void task.destroy().catch(() => {})
      docs.clear()
    }
  }, [sourceUrl, url])
  function goTarget(page: number) {
    setReviewVisit(null)
    setTarget(page); setSelected(null)
    const source = mapping.pages.find(p => p.translated_page_index === page)?.source_page_index
    if (linked && source !== undefined && source !== sourcePage) changePage(source)
  }
  function revealHit(hit: DocumentHit) {
    setReviewVisit(null)
    setSelected(null)
    setLanguage(current => current === 'split' ? current : searchTarget)
    setSearchVisit(value => value + 1)
    if (searchTarget === 'source') {
      if (hit.page !== sourcePage) changePage(hit.page)
    } else if (hit.page !== translatedPage) goTarget(hit.page)
  }
  // A page turn, a focus switch or a sync toggle must not restart the whole-document search.
  const revealCurrentHit = useRef(revealHit)
  revealCurrentHit.current = revealHit
  function jumpToHit(index: number) {
    if (!hits.length) return
    const bounded = ((index % hits.length) + hits.length) % hits.length
    setHitIndex(bounded)
    revealHit(hits[bounded])
  }
  useEffect(() => {
    const controller = new AbortController()
    setResultSet(null)
    setHitIndex(0)
    if (!term) return
    const handle = window.setTimeout(async () => {
      try {
        const module = await import('pdfjs-dist')
        if (controller.signal.aborted) return
        let task = searchDocs.current.get(searchUrl)
        if (!task) {
          task = module.getDocument({ url: searchUrl, withCredentials: false, disableRange: true })
          searchDocs.current.set(searchUrl, task)
        }
        const doc = await task.promise
        if (controller.signal.aborted) return
        const found = await searchDocument(doc, term, 300, controller.signal)
        if (controller.signal.aborted) return
        setResultSet({ term, kind: searchTarget, hits: found })
        if (found.length) revealCurrentHit.current(found[0])
      } catch {
        if (!controller.signal.aborted) {
          const failed = searchDocs.current.get(searchUrl)
          searchDocs.current.delete(searchUrl)
          void failed?.destroy().catch(() => {})
          setResultSet({ term, kind: searchTarget, hits: [], failed: true })
        }
      }
    }, 240)
    return () => { controller.abort(); window.clearTimeout(handle) }
  }, [term, searchTarget, searchUrl])
  function selectAnchor(side: SearchTarget, id: string) {
    const n = Number(id), a = mapping.anchors[n]
    if (!a || !linked) return
    setReviewVisit(null)
    setAnchorVisit(previous => ({side, visit:previous.visit + 1}))
    setSelected(n); setTarget(a.translated_page_index)
    if (side === 'target' && sourcePage !== a.source_page_index) changePage(a.source_page_index)
  }
  function selectSearchMatch(side: SearchTarget, id: string) {
    const anchor = mapping.anchors[Number(id)]
    // Switching focus can remount a PDF and measure the same hit again. Only
    // a new search visit can replace an explicitly chosen research location.
    if (!anchor || appliedSearchVisit.current === searchVisit) return
    appliedSearchVisit.current = searchVisit
    selectAnchor(side, id)
    pickRegion(side, {anchorId:id, box:side === 'source' ? anchor.source_bbox : anchor.translated_bbox})
  }
  async function copySelection() {
    const text = window.getSelection()?.toString() ?? ''
    if (!text.trim()) { setCopyNote('请先在页面上选中文字'); return }
    try {
      await navigator.clipboard.writeText(text)
      setCopyNote(`已复制 ${text.trim().length} 个字符`)
    } catch { setCopyNote('浏览器拒绝了剪贴板写入') }
  }
  const activeHit = hits[hitIndex]
  const currentPage = searchTarget === 'source' ? sourcePage : translatedPage
  const activeMatch = activeHit && activeHit.page === currentPage ? activeHit.pageMatch : -1
  const countLabel = !term ? '' : !currentResults ? '搜索中…'
    : currentResults.failed ? '无法读取搜索文本，请重试'
    : hits.length ? `第 ${Math.min(hitIndex + 1, hits.length)} / ${hits.length} 处`
    : '未找到匹配'
  const anchors = mapping.anchors.map((a, i) => ({ ...a, id: String(i) }))
  const anchorKey = (anchor: typeof anchors[number]) => anchor.role === 'formula'
    ? `${anchor.block_id}:formula:${anchor.formula_id}` : anchor.block_id
  const pageAnchors = anchors.filter(a => sourceBoxes(a, sourcePage).length)
  const sourceAnchors = pageAnchors.filter((anchor, index, all) =>
    all.findIndex(other => anchorKey(other) === anchorKey(anchor)) === index,
  ).flatMap(anchor => {
    const active = selected === null ? undefined : anchors[selected]
    const matching = active && anchorKey(active) === anchorKey(anchor)
    const visible = matching && sourceBoxes(active,sourcePage).length ? active : anchor
    return sourceBoxes(visible,sourcePage).map(box => ({id: visible.id, role: visible.role, box}))
  })
  return <section className="bilingual" aria-label="中英对照阅读">
    <div className="row"><label><input type="checkbox" checked={linked} onChange={e => {
      setLinked(e.target.checked); setSelected(null)
      if (translatedPage !== undefined) setTarget(translatedPage)
    }}/> 同步页码与段落</label>
      <TranslationReviews publication={result.item} project={project}/>
      <a href={url} download="translated.pdf">下载中文 PDF</a></div>
    <div className="reader-search" role="search">
      <select aria-label="搜索范围" value={searchTarget}
        onChange={e => setSearchTarget(e.target.value as SearchTarget)}>
        <option value="target">中文译本</option>
        <option value="source">原文</option>
      </select>
      <input ref={searchInput} aria-label={searchTarget === 'target' ? '在译文中搜索' : '在原文中搜索'} type="search"
        placeholder="在页面中查找并高亮" value={query} onChange={e => { setSelected(null); setQuery(e.target.value) }}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); jumpToHit(hitIndex + 1) } }} />
      <span className="reader-search__count" data-testid="search-count" role="status">{countLabel}</span>
      <button type="button" className="button" disabled={!hits.length}
        onMouseDown={e => { if (document.activeElement === searchInput.current) e.preventDefault() }}
        onClick={() => jumpToHit(hitIndex - 1)}>上一处</button>
      <button type="button" className="button" disabled={!hits.length}
        onMouseDown={e => { if (document.activeElement === searchInput.current) e.preventDefault() }}
        onClick={() => jumpToHit(hitIndex + 1)}>下一处</button>
      <button type="button" className="button" onClick={copySelection}>复制所选</button>
      {copyNote ? <span className="hint" data-testid="copy-note">{copyNote}</span> : null}
    </div>
    <div className="reader-tabs comparison-focus" role="group" aria-label="对照布局">
      <button className="button" aria-pressed={language === 'split'} onClick={() => setLanguage('split')}>并排对照</button>
      <button className="button" aria-pressed={language === 'source'} onClick={() => setLanguage('source')}>专注原文</button>
      <button className="button" aria-pressed={language === 'target'} onClick={() => setLanguage('target')}>专注中文</button>
    </div>
    <div className={'comparison-pages' + (language === 'split' ? ' comparison-pages--wide' : '')}>
      {language !== 'target' && <section key="source">
        <div className="comparison-bar"><h2>原文{!sourceMissing && ` · 第 ${sourcePage + 1} 页`}</h2></div>
        {sourceMissing ? <p className="hint">原文缺少精确定位。</p> : <PdfViewer fileUrl={sourceUrl} pageIndex={sourcePage} zoom={zoom} onRenderedZoom={onRenderedZoom} savedPositions={sourcePositions.current}
          onRegionPick={pick => pickRegion('source', pick)}
          highlight={sourceLocation?.bbox} scrollToHighlight={Boolean(sourceLocation)}
          locationVisit={sourceLocation ? location.key : undefined}
          selectedAnchor={selected === null ? null : String(selected)}
          anchorVisit={anchorVisit.side === 'target' ? anchorVisit.visit : undefined}
          onAnchor={linked ? id => selectAnchor('source', id) : undefined}
          viewportRef={sourceViewport} onViewportScroll={linked && language === 'split' ? p => followViewport('source', p) : undefined}
          onSearchAnchor={id => selectSearchMatch('source', id)}
          anchors={sourceAnchors}
          searchQuery={searchTarget === 'source' ? currentResults?.term : undefined} searchVisit={searchVisit}
          activeMatch={searchTarget === 'source' ? activeMatch : -1}/>}</section>}
      {language !== 'source' && <section key="target">
        <div className="comparison-bar"><h2>中文译本{!targetMissing && translatedPage !== undefined ? ` · 第 ${translatedPage + 1} 页` : ''}</h2>
          {!targetMissing && <select aria-label="译文页码" value={translatedPage ?? ''}
            onChange={e => goTarget(Number(e.target.value))}>
            {translatedPage === undefined && <option value="">暂无对应页</option>}
            {mapping.pages.map(p => <option key={p.translated_page_index} value={p.translated_page_index}>
              原文第 {p.source_page_index + 1} 页{p.continuation ? ` · 续 ${p.continuation}` : ''}</option>)}
          </select>}</div>
        {targetMissing ? <p className="hint">译文缺少精确定位。</p> : translatedPage === undefined ? <p>此页暂无对应译文。</p>
          : <PdfViewer fileUrl={url} pageIndex={translatedPage} zoom={zoom} onRenderedZoom={onRenderedZoom} savedPositions={targetPositions.current}
            onRegionPick={pick => pickRegion('target', pick)}
            highlight={targetLocation?.bbox} scrollToHighlight={Boolean(targetLocation)}
            locationVisit={targetLocation ? location.key : undefined}
            selectedAnchor={selected === null ? null : String(selected)}
            anchorVisit={anchorVisit.side === 'source' ? anchorVisit.visit : undefined}
            onAnchor={linked ? id => selectAnchor('target', id) : undefined}
            viewportRef={targetViewport} onViewportScroll={linked && language === 'split' ? p => followViewport('target', p) : undefined}
            onSearchAnchor={id => selectSearchMatch('target', id)}
            anchors={anchors.filter(a => a.translated_page_index === translatedPage)
              .map(a => ({ id: a.id, role: a.role, box: a.translated_bbox }))}
            searchQuery={searchTarget === 'target' ? currentResults?.term : undefined} searchVisit={searchVisit}
            activeMatch={searchTarget === 'target' ? activeMatch : -1}/>}</section>}
    </div>
  </section>
}
