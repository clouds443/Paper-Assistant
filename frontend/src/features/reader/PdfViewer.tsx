import { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type Ref } from 'react'
import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { CitationOverlay, citationButtonAt } from './CitationOverlay'
import type { Mention } from '../../api/citations'
import type { PublicationRecord } from '../../api/endpoints'
import type { BBox } from './types'
import { matchGroups, textLayerItems, type LayerItem, type Rect } from './textLayer'
import { readingQuoteRects } from './readingQuote'
import { selectionExcerpt, type PdfRegionPick } from './researchSelection'
import { readingLine, type ScrollReceiver } from './linkedScroll'
pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

export interface PdfViewerProps {
  anchors?: { id: string; box: BBox; role?: string }[]
  onSearchAnchor?: (id: string) => void
  selectedAnchor?: string | null
  onAnchor?: (id: string) => void
  anchorVisit?: number
  viewportRef?: Ref<ScrollReceiver>
  onViewportScroll?: ScrollReceiver
  onRegionPick?: (pick: PdfRegionPick) => void
  citations?: Mention[]
  onCitation?: (mention:Mention)=>void
  activeCitationId?: string | null
  positionKey?: string
  savedPositions?: Map<number, { left: number; top: number }>
  fileUrl: string
  pageIndex: number
  highlight?: BBox | null
  readingTarget?: { text: string; start: number; end: number } | null
  scrollToHighlight?: boolean
  /** Identifies an explicit paragraph or page-only location, including repeated visits. */
  locationVisit?: string
  pageGeometry?: { width: number; height: number; rotation?: number }
  zoom?: number
  onRenderedZoom?: (zoom: number) => void
  onDocumentInfo?: (info: { pages: number }) => void
  /** Case-insensitive search term; matches are highlighted on this page. */
  searchQuery?: string
  /** Zero-based index (within this page) of the match to emphasise. */
  activeMatch?: number
  /** Changes even when navigating back to the only occurrence on a page. */
  searchVisit?: number
  /** Called when the number of matches on the rendered page changes. */
  onMatchCount?: (count: number) => void
  ocrRegions?: PublicationRecord[]
}

function selectedRange(layer: HTMLElement | null): Range | null {
  const selection = window.getSelection()
  if (!layer || !selection?.rangeCount || selection.isCollapsed) return null
  const range = selection.getRangeAt(0)
  return layer.contains(range.startContainer) || layer.contains(range.endContainer) ? range : null
}

function innerPageWidth(scroll: HTMLElement) {
  const css = getComputedStyle(scroll)
  // clientWidth excludes borders and the scrollbar, but includes padding.
  return (scroll.clientWidth || scroll.getBoundingClientRect().width) -
    (parseFloat(css.paddingLeft) || 0) - (parseFloat(css.paddingRight) || 0)
}

function selectTouchedWord(layer: HTMLElement | null, x: number, y: number) {
  if (!layer || selectedRange(layer)) return
  const caret = document.caretRangeFromPoint?.(x, y)
  const text = caret?.startContainer
  if (!caret || !(text instanceof Text) || !text.length || !layer.contains(text)) return
  const offset = Math.min(caret.startOffset, text.length - 1)
  const word = new Intl.Segmenter('zh', { granularity: 'word' }).segment(text.data).containing(offset)
  if (!word?.isWordLike) return
  const range = document.createRange()
  range.setStart(text, word.index)
  range.setEnd(text, word.index + word.segment.length)
  const selection = window.getSelection()
  selection?.removeAllRanges()
  selection?.addRange(range)
}

export function PdfViewer({ fileUrl, pageIndex, highlight, readingTarget, scrollToHighlight, locationVisit, pageGeometry, zoom = 1, onRenderedZoom, onDocumentInfo, citations=[], onCitation, activeCitationId, positionKey, savedPositions, anchors, selectedAnchor, onAnchor, anchorVisit, viewportRef, onViewportScroll, onRegionPick, onSearchAnchor, searchQuery, activeMatch = -1, searchVisit, onMatchCount, ocrRegions }: PdfViewerProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const layerRef = useRef<HTMLDivElement>(null)
  const selecting = useRef(false)
  const callback = useRef(onDocumentInfo)
  useEffect(() => { callback.current = onDocumentInfo }, [onDocumentInfo])
  const reportedMatches = useRef(-1)
  const [loaded, setLoaded] = useState<{ url: string; doc: pdfjs.PDFDocumentProxy } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [availableWidth, setAvailableWidth] = useState(0)
  const [stageSize, setStageSize] = useState({ width: 0, height: 0 })
  const [naturalSize, setNaturalSize] = useState<{ width: number; height: number } | null>(null)
  const [ready, setReady] = useState<string | null>(null)
  const [layer, setLayer] = useState<{ key: string; items: LayerItem[] } | null>(null)
  const [measuredHits, setMeasuredHits] = useState<{ layer: typeof layer; term: string; groups: Rect[][] } | null>(null)
  const activeSearchMark = useRef<HTMLDivElement>(null)
  const lastSearchLocation = useRef<string | null>(null)
  const searchLayoutWidth = useRef(0)
  const alignment = useRef({ anchors, onSearchAnchor })
  alignment.current = { anchors, onSearchAnchor }
  const [readingRects, setReadingRects] = useState<Rect[]>([])
  const firstReadingMark = useRef<HTMLDivElement>(null)
  const blockMark = useRef<HTMLDivElement>(null)
  const lastLocated = useRef<{ element: HTMLElement; target: PdfViewerProps['readingTarget']; route?: string } | null>(null)
  const renderQueue = useRef<Promise<void>>(Promise.resolve())
  const key = `${fileUrl}|${pageIndex}|${zoom}|${availableWidth}`
  const measure = useCallback(() => {
    const scroll = scrollRef.current
    const stage = stageRef.current
    if (scroll) {
      const width = innerPageWidth(scroll)
      setAvailableWidth(current => Math.abs(current - width) < 1 ? current : Math.max(0, width))
    }
    if (stage) {
      const { width, height } = stage.getBoundingClientRect()
      setStageSize(current => current.width === width && current.height === height ? current : { width, height })
    }
  }, [])
  useEffect(() => {
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    if (scrollRef.current) observer.observe(scrollRef.current)
    if (stageRef.current) observer.observe(stageRef.current)
    return () => observer.disconnect()
  }, [measure])
  useEffect(() => {
    let cancelled = false
    setLoaded(null); setError(null); setReady(null); setNaturalSize(null); setLayer(null)
    // Opening a review can unmount the original or a comparison pane mid-fetch. In PDF.js
    // 6.4 an aborted range reader can reject outside the loading task.
    const task = pdfjs.getDocument({ url: fileUrl, withCredentials: false, disableRange: true })
    void task.promise.then(doc => {
      if (cancelled) return
      setLoaded({ url: fileUrl, doc }); callback.current?.({ pages: doc.numPages })
    }).catch((caught: unknown) => { if (!cancelled) setError(caught instanceof Error ? caught.message : 'PDF 加载失败') })
    return () => { cancelled = true; void task.destroy().catch(() => {}) }
  }, [fileUrl])
  useEffect(() => {
    setReady(null); setError(null)
    if (!loaded || loaded.url !== fileUrl || !availableWidth) return
    let cancelled = false
    let task: pdfjs.RenderTask | undefined
    renderQueue.current = renderQueue.current.catch(() => {}).then(async () => {
      if (cancelled) return
      if (pageIndex < 0 || pageIndex >= loaded.doc.numPages) throw new Error('页码超出 PDF 范围')
      const page = await loaded.doc.getPage(pageIndex + 1)
      if (cancelled || !canvasRef.current) return
      const natural = page.getViewport({ scale: 1 })
      setNaturalSize({ width: natural.width, height: natural.height })
      const scale = availableWidth * zoom / natural.width
      const viewport = page.getViewport({ scale: scale * Math.max(2, window.devicePixelRatio || 1) })
      const canvas = canvasRef.current
      canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height)
      const context = canvas.getContext('2d')
      if (!context) throw new Error('canvas 2d context unavailable')
      task = page.render({ canvasContext: context, viewport, canvas })
      // Serialize actual render completion; cancelled tasks must release this canvas
      // before the next page/zoom/version can use it.
      await task.promise
      // The text layer is optional: a page without extractable text (a scan) or a
      // test double without getTextContent must still render the page itself.
      let content: Awaited<ReturnType<typeof page.getTextContent>> | null = null
      try {
        content = await page.getTextContent()
      } catch {
        content = null
      }
      if (cancelled) return
      // The text layer is positioned in CSS pixels over the stage, not in the
      // canvas backbuffer (which is scaled by devicePixelRatio).
      const cssViewport = page.getViewport({ scale: (availableWidth * zoom) / natural.width })
      setLayer(content ? { key, items: textLayerItems(content, cssViewport, ocrRegions) } : null)
      setReady(key); measure()
    }).catch((caught: unknown) => { if (!cancelled) setError(caught instanceof Error ? caught.message : '页面渲染失败') })
    return () => { cancelled = true; task?.cancel() }
  }, [loaded, fileUrl, pageIndex, zoom, availableWidth, key, measure, ocrRegions])
  useEffect(() => { measure() }, [naturalSize, zoom, measure])
  useLayoutEffect(() => {
    if (ready === key && availableWidth && stageRef.current)
      onRenderedZoom?.(Math.round(100 * stageRef.current.getBoundingClientRect().width / availableWidth) / 100)
  }, [ready, key, availableWidth, onRenderedZoom])
  const programmaticScroll = useRef<{ left: number; top: number } | null>(null)
  const lastScrollTop = useRef(0)
  const geometry = pageGeometry ?? naturalSize
  useImperativeHandle(viewportRef, () => ({ y, fraction }) => {
    const node = scrollRef.current, stage = stageRef.current
    if (!node || !stage || ready !== key || !geometry || !stage.clientHeight) return
    const limit = node.scrollHeight - node.clientHeight
    node.scrollTop = fraction <= 0 ? 0 : fraction >= 1 ? limit :
      stage.offsetTop + y * stage.clientHeight / geometry.height - readingLine * node.clientHeight
    programmaticScroll.current = { left: node.scrollLeft, top: node.scrollTop }
    if (limit > 0 && stage.clientWidth)
      savedPositions?.set(pageIndex, {left:node.scrollLeft/stage.clientWidth, top:node.scrollTop/stage.clientHeight})
  }, [ready, key, geometry, savedPositions, pageIndex])
  useLayoutEffect(() => {
    const saved = savedPositions?.get(pageIndex), node = scrollRef.current, stage = stageRef.current
    if (!node || !stage || !saved || ready !== key) return
    node.scrollLeft = saved.left * stage.clientWidth
    node.scrollTop = saved.top * stage.clientHeight
    programmaticScroll.current = { left: node.scrollLeft, top: node.scrollTop }
  }, [savedPositions, pageIndex, ready, key])
  const term = searchQuery?.trim() ?? ''
  // Search highlights are measured from the rendered text layer, so they follow
  // zoom/page changes exactly instead of recomputing glyph geometry.
  useEffect(() => {
    if (ready !== key || !layer || layer.key !== key) return
    const node = layerRef.current
    const groups = term ? matchGroups(node, term) : []
    setMeasuredHits({ layer, term, groups })
    if (reportedMatches.current !== groups.length) {
      reportedMatches.current = groups.length
      onMatchCount?.(groups.length)
    }
  }, [ready, key, layer, term, onMatchCount])
  const hits = ready === key && layer?.key === key && measuredHits?.layer === layer && measuredHits.term === term
    ? measuredHits.groups : undefined
  useEffect(() => {
    const mark = activeSearchMark.current, node = scrollRef.current
    const rect = hits?.[activeMatch]?.[0], stage = stageRef.current
    if (!term || activeMatch < 0) lastSearchLocation.current = null
    if (!rect || !mark || !node || !stage) return
    const geometry = pageGeometry ?? naturalSize
    const width = stage.clientWidth, height = stage.clientHeight
    const x = geometry && (rect.x + rect.width / 2) * geometry.width / width
    const y = geometry && (rect.y + rect.height / 2) * geometry.height / height
    const area = (b: BBox) => (b.x1-b.x0) * (b.y1-b.y0)
    const containing = x != null && y != null ? alignment.current.anchors?.filter(({ box }) =>
      x >= box.x0 && x <= box.x1 && y >= box.y0 && y <= box.y1
    ).sort((a,b) => area(a.box)-area(b.box))[0] : undefined
    const paragraph = containing && Array.from(stage.querySelectorAll<HTMLElement>('[data-anchor-id]'))
      .find(element => element.dataset.anchorId === containing.id)
    function reveal() {
      if (!node || !mark) return
      const visual = window.visualViewport
      const viewTop = visual?.offsetTop ?? 0, viewLeft = visual?.offsetLeft ?? 0
      const viewHeight = visual?.height ?? window.innerHeight, viewWidth = visual?.width ?? window.innerWidth
      const box = paragraph?.getBoundingClientRect()
      const target = paragraph && box && box.height <= Math.min(node.clientHeight, viewHeight) &&
        box.width <= Math.min(node.clientWidth, viewWidth) ? paragraph : mark
      target.scrollIntoView?.({ block: 'center', inline: 'center', behavior: 'instant' })
      // Mobile keyboards and pinch zoom can leave a smaller visual viewport.
      const r = mark.getBoundingClientRect(), clip = node.getBoundingClientRect()
      if (r.top < Math.max(viewTop, clip.top) || r.bottom > Math.min(viewTop + viewHeight, clip.top + node.clientHeight) ||
          r.left < Math.max(viewLeft, clip.left) || r.right > Math.min(viewLeft + viewWidth, clip.left + node.clientWidth)) {
        mark.scrollIntoView?.({ block: 'center', inline: 'center', behavior: 'instant' })
        const final = mark.getBoundingClientRect()
        if (final.top < viewTop || final.bottom > viewTop + viewHeight)
          window.scrollBy({ top: (final.top + final.bottom)/2 - viewTop - viewHeight/2, behavior: 'instant' })
      }
      programmaticScroll.current = { top: node.scrollTop, left: node.scrollLeft }
    }
    const searchLocation = JSON.stringify([fileUrl, pageIndex, term, activeMatch, searchVisit])
    if (lastSearchLocation.current !== searchLocation) {
      lastSearchLocation.current = searchLocation
      if (containing) alignment.current.onSearchAnchor?.(containing.id)
      reveal()
    } else if (searchLayoutWidth.current !== availableWidth && searchLayoutWidth.current > 0) reveal()
    searchLayoutWidth.current = availableWidth
    window.visualViewport?.addEventListener('resize', reveal)
    return () => window.visualViewport?.removeEventListener('resize', reveal)
  }, [activeMatch, hits, searchVisit, pageGeometry, naturalSize, fileUrl, pageIndex, term, availableWidth])
  useEffect(() => {
    const node = scrollRef.current
    if (!node || !positionKey || ready !== key) return
    const y = Number(sessionStorage.getItem(positionKey + ':scroll')) || 0
    const x = Number(sessionStorage.getItem(positionKey + ':scrollX')) || 0
    node.scrollTop = y * Math.max(0, node.scrollHeight - node.clientHeight)
    node.scrollLeft = x * Math.max(0, node.scrollWidth - node.clientWidth)
    programmaticScroll.current = { left: node.scrollLeft, top: node.scrollTop }
  }, [positionKey, ready, key])
  useEffect(() => {
    if (!onRegionPick || !geometry || ready !== key) return
    const capture = () => {
      if (selecting.current) return
      const layer = layerRef.current
      const range = selectedRange(layer)
      const stage = stageRef.current?.getBoundingClientRect()
      if (!layer || !range || !stage?.width || !stage.height || !layer.contains(range.commonAncestorContainer)) return
      const text = selectionExcerpt(range.toString())
      if (!text) return
      const rect = range.getBoundingClientRect()
      const x = (v: number) => Math.min(geometry.width, Math.max(0, (v - stage.left) * geometry.width / stage.width))
      const y = (v: number) => Math.min(geometry.height, Math.max(0, (v - stage.top) * geometry.height / stage.height))
      const box = {x0:x(rect.left), y0:y(rect.top), x1:x(rect.right), y1:y(rect.bottom)}
      if (box.x1 > box.x0 && box.y1 > box.y0) onRegionPick({text, box})
    }
    // Updating the question's excerpt changes the height of the toolbar. Wait
    // until drag selection ends so the selectable PDF stays under the pointer.
    let frame = 0
    const finishSelection = () => {
      if (!selecting.current) return
      selecting.current = false
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(capture)
    }
    document.addEventListener('selectionchange', capture)
    document.addEventListener('pointerup', finishSelection)
    document.addEventListener('pointercancel', finishSelection)
    return () => {
      document.removeEventListener('selectionchange', capture)
      document.removeEventListener('pointerup', finishSelection)
      document.removeEventListener('pointercancel', finishSelection)
      cancelAnimationFrame(frame)
    }
  }, [onRegionPick, geometry, key, ready])
  const left = highlight?.x0, right = highlight?.x1, top = highlight?.y0, bottom = highlight?.y1
  useEffect(() => {
    if (!readingTarget || ready !== key || layer?.key !== key || !layerRef.current ||
        !geometry?.width || !geometry.height || !stageSize.width || !stageSize.height ||
        left == null || top == null || right == null || bottom == null) {
      setReadingRects(previous => previous.length ? [] : previous)
      return
    }
    const sx = stageSize.width / geometry.width, sy = stageSize.height / geometry.height
    const rects = readingQuoteRects(layerRef.current, { x0: left*sx, x1: right*sx, y0: top*sy, y1: bottom*sy }, readingTarget.text, readingTarget)
    setReadingRects(rects)
  }, [readingTarget, ready, key, layer, geometry?.width, geometry?.height, stageSize.width, stageSize.height, left, top, right, bottom])
  const showHighlight = ready === key && highlight && geometry && geometry.width > 0 && geometry.height > 0 && stageSize.width > 0 && stageSize.height > 0
  const lastAnchorVisit = useRef<number | undefined>(undefined)
  const selectedBox = scrollToHighlight ? highlight : activeMatch < 0 && anchorVisit !== undefined ? anchors?.find(a => a.id === selectedAnchor)?.box : null
  useEffect(() => {
    const node = scrollRef.current
    if (!node || !geometry || !selectedBox || ready !== key || !stageSize.height) return
    if (!scrollToHighlight) {
      if (anchorVisit === lastAnchorVisit.current) return
      lastAnchorVisit.current = anchorVisit
    }
    const line = readingTarget && readingRects[0]
    const top = line ? line.y : selectedBox.y0 * stageSize.height / geometry.height
    const left = line ? line.x : selectedBox.x0 * stageSize.width / geometry.width
    if (top < node.scrollTop || top > node.scrollTop + node.clientHeight * .8)
      node.scrollTop = Math.max(0, top - node.clientHeight * .18)
    if (left < node.scrollLeft || left > node.scrollLeft + node.clientWidth * .8)
      node.scrollLeft = Math.max(0, left - node.clientWidth * .12)
    programmaticScroll.current = { top: node.scrollTop, left: node.scrollLeft }
  }, [selectedBox, ready, key, stageSize, geometry, readingTarget, readingRects, scrollToHighlight, anchorVisit])
  useEffect(() => {
    const element = firstReadingMark.current ?? blockMark.current ?? (locationVisit && !highlight ? stageRef.current : null)
    const visit = locationVisit ?? positionKey
    const node = scrollRef.current
    if (!scrollToHighlight || ready !== key || !element || !node || (lastLocated.current?.element === element &&
        lastLocated.current.target === readingTarget && lastLocated.current.route === visit)) return
    // On phones the PDF scrollport itself is often below the reader toolbar.
    // Bring the line into both scrollports only when following a new locator.
    element.scrollIntoView?.({ block: element === stageRef.current ? 'start' : 'center', inline: 'nearest', behavior: 'instant' })
    programmaticScroll.current = { top: node.scrollTop, left: node.scrollLeft }
    lastLocated.current = { element, target: readingTarget, route: visit }
  }, [scrollToHighlight, showHighlight, readingTarget, readingRects, positionKey, ready, key, locationVisit, highlight])
  const displayWidth = availableWidth * zoom
  const stageHeight = naturalSize && displayWidth ? displayWidth * naturalSize.height / naturalSize.width : 0
  const [hoveredCitation, setHoveredCitation] = useState<string | null>(null)
  const pressAt = useRef<{ x: number; y: number; pointer: number; key: string; stage: DOMRect; button: HTMLButtonElement | null; selection: Range | null } | null>(null)
  const holdTimer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(holdTimer.current), [key])
  const jumpAt = (clientX: number, clientY: number) => {
    if ((!onRegionPick && (!anchors?.length || !onAnchor)) || !geometry || !stageRef.current) return
    const rect = stageRef.current.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    const x = (clientX - rect.left) * geometry.width / rect.width
    const y = (clientY - rect.top) * geometry.height / rect.height
    const inside = (anchors ?? []).filter(a => x >= a.box.x0 - 1 && x <= a.box.x1 + 1
      && y >= a.box.y0 - 1 && y <= a.box.y1 + 1)
    const area = (a: {box:BBox}) => (a.box.x1-a.box.x0)*(a.box.y1-a.box.y0)
    const anchor = inside.sort((a, b) => area(a) - area(b))[0]
    if (anchor) {
      onAnchor?.(anchor.id)
      onRegionPick?.({box:anchor.box, anchorId:anchor.id})
    } else {
      onRegionPick?.({box:{x0:x, x1:x, y0:y, y1:y}})
    }
  }
  return <div ref={scrollRef} className={`pdf${error ? ' pdf--error' : ''}`} aria-label={`第 ${pageIndex + 1} 页`} onScroll={() => {
    const node = scrollRef.current
    if (!node) return
    pressAt.current = null
    if (positionKey) {
      sessionStorage.setItem(positionKey + ':scroll', String(node.scrollTop / Math.max(1, node.scrollHeight - node.clientHeight)))
      sessionStorage.setItem(positionKey + ':scrollX', String(node.scrollLeft / Math.max(1, node.scrollWidth - node.clientWidth)))
    }
    // CSS changes the scrollport before ResizeObserver delivers the new width.
    // Chrome may emit a clamped (0,0) scroll from the *previous* page geometry.
    if (ready !== key || Math.abs(innerPageWidth(node) - availableWidth) >= 1) return
    const stage = stageRef.current
    const movedVertically = lastScrollTop.current !== node.scrollTop
    lastScrollTop.current = node.scrollTop
    const last = programmaticScroll.current
    if (last && Math.abs(node.scrollTop - last.top) < 1 && Math.abs(node.scrollLeft - last.left) < 1) return
    programmaticScroll.current = null
    if (savedPositions && stage?.clientWidth && stage.clientHeight)
      savedPositions.set(pageIndex, { left: node.scrollLeft/stage.clientWidth, top: node.scrollTop/stage.clientHeight })
    const limit = node.scrollHeight - node.clientHeight
    if (onViewportScroll && movedVertically && geometry && stage?.clientHeight && limit > 0) {
      const fraction = Math.max(0, Math.min(1, node.scrollTop / limit))
      const y = (node.scrollTop + readingLine * node.clientHeight - stage.offsetTop) * geometry.height / stage.clientHeight
      onViewportScroll({y, fraction})
    }
  }}>
    {error ? <p role="alert">{error}</p> : null}
    <div ref={stageRef} className="pdf__stage" data-render-ready={ready === key}
         onPointerDown={event => {
           if (!event.isPrimary || event.button !== 0 || ready !== key) return
           selecting.current = Boolean(onRegionPick)
           const { clientX, clientY, currentTarget } = event
           pressAt.current = { x: clientX, y: clientY, pointer: event.pointerId, key, stage: currentTarget.getBoundingClientRect(),
             button: onCitation ? citationButtonAt(currentTarget, clientX, clientY) : null,
             selection: selectedRange(layerRef.current)?.cloneRange() ?? null }
           if (event.pointerType === 'touch' && layerRef.current?.contains(event.target as Node)) {
             const press = pressAt.current
             window.clearTimeout(holdTimer.current)
             holdTimer.current = window.setTimeout(() => {
               if (pressAt.current !== press) return
               // Some touch browsers leave transparent PDF text runs unselected.
               // Keep native selection when present, otherwise select the word under the finger.
               selectTouchedWord(layerRef.current, clientX, clientY)
               pressAt.current = null
             }, 650)
           }
         }}
         onPointerMove={event => {
           const start = pressAt.current
           if (start?.pointer === event.pointerId && Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) pressAt.current = null
           if (onCitation && event.pointerType === 'mouse' && !event.buttons) {
             setHoveredCitation(citationButtonAt(event.currentTarget, event.clientX, event.clientY)?.dataset.mentionId ?? null)
           }
         }}
         onPointerLeave={() => { pressAt.current = null; setHoveredCitation(null) }}
         onPointerCancel={() => { pressAt.current = null }}
         onPointerUp={event => {
           window.clearTimeout(holdTimer.current)
           const start = pressAt.current
           pressAt.current = null
           if (!start || start.pointer !== event.pointerId || start.key !== key || ready !== key) return
           if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) return
           const stage = event.currentTarget.getBoundingClientRect()
           if (stage.left !== start.stage.left || stage.top !== start.stage.top) return
           const selection = selectedRange(layerRef.current)
           if (selection && (!start.selection || selection.compareBoundaryPoints(Range.START_TO_START, start.selection) !== 0 ||
             selection.compareBoundaryPoints(Range.END_TO_END, start.selection) !== 0)) return
           if (start.button) {
             if (citationButtonAt(event.currentTarget, event.clientX, event.clientY) !== start.button) return
             // Forward to the same accessible control used by keyboard activation.
             start.button.focus({ preventScroll: true })
             start.button.click()
           } else {
             jumpAt(event.clientX, event.clientY)
           }
         }}
         style={{ width: displayWidth || '100%', height: stageHeight || undefined }}>
      <canvas ref={canvasRef} className="pdf__canvas" style={{ visibility: ready === key ? 'visible' : 'hidden' }} />
      {ready === key && onCitation && <CitationOverlay mentions={citations} pageIndex={pageIndex} width={displayWidth}
        height={stageHeight} onOpen={onCitation} activeId={activeCitationId} hoveredId={hoveredCitation} />}
      {ready === key && geometry && anchors?.map((a,i) => <button type="button" key={a.id+':'+i} className="aligned-region"
        data-anchor-id={a.id} disabled={!onAnchor}
        aria-label={`定位对照段落 ${i+1}`} aria-pressed={selectedAnchor === a.id} onClick={() => {
          onAnchor?.(a.id); onRegionPick?.({box:a.box, anchorId:a.id})
        }}
        style={{zIndex:Math.max(1,Math.ceil(1000000/((a.box.x1-a.box.x0)*(a.box.y1-a.box.y0)))),left:100*a.box.x0/geometry.width+'%', top:100*a.box.y0/geometry.height+'%',
          width:100*(a.box.x1-a.box.x0)/geometry.width+'%',height:100*(a.box.y1-a.box.y0)/geometry.height+'%'}} />)}
      {hits?.map((group, groupIndex) => group.map((hit, rectIndex) =>
        <div key={`hit-${groupIndex}-${rectIndex}`}
             ref={groupIndex === activeMatch && rectIndex === 0 ? activeSearchMark : undefined}
             className={'pdf__hit' + (groupIndex === activeMatch ? ' is-active' : '')}
             data-testid="pdf-search-hit"
             data-active={groupIndex === activeMatch ? 'true' : undefined}
             style={{ left: hit.x, top: hit.y, width: hit.width, height: hit.height }} />))}
      {ready === key && layer && layer.key === key ? <div ref={layerRef} className="pdf__text" data-testid="pdf-text-layer"
        data-items={layer.items.length}>
        {layer.items.map((item, index) => <span key={index} style={{
          left: item.left, top: item.top, fontSize: item.fontSize, fontFamily: `"${item.fontFamily}"`,
          transform: `scaleX(${item.scaleX})`,
        }}>{item.text}</span>)}
      </div> : null}
      {readingTarget && ready === key && readingRects.map((rect, i) => <div key={i} className="pdf__hit pdf__reading-hit"
        ref={i === 0 ? firstReadingMark : undefined} data-testid="reading-quote-highlight" aria-hidden="true"
        style={{ left: rect.x, top: rect.y, width: rect.width, height: rect.height }} />)}
      {showHighlight && (!readingTarget || !readingRects.length) ? <div ref={blockMark} className="pdf__highlight" data-testid="pdf-highlight" data-page-ready="true" style={{
        left: highlight.x0 * stageSize.width / geometry.width,
        top: highlight.y0 * stageSize.height / geometry.height,
        width: (highlight.x1 - highlight.x0) * stageSize.width / geometry.width,
        height: (highlight.y1 - highlight.y0) * stageSize.height / geometry.height,
      }} /> : null}
    </div>
    {showHighlight && readingTarget && !readingRects.length && <span className="pdf__location-note" role="status">已定位到原段，此页文字层无法精确标出原句。</span>}
    {!error && ready !== key ? <span className="hint pdf__loading">正在渲染原文…</span> : null}
  </div>
}
