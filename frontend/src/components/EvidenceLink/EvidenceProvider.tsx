import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { getEvidence, getPaper, type EvidenceRef, type PaperView } from '../../api/endpoints'
import {tableLocator} from '../../api/tableLocator'
import { EvidenceCache } from './evidenceCache'
import { EvidenceDrawer } from './EvidenceDrawer'
import { buildEvidenceReaderPath } from './evidenceRoute'
import { excerptOffset, sameEvidenceSource, type ReadingExcerpt } from './readingEvidence'
import './evidence.css'

export interface EvidenceOpenRequest {
  evidenceId: string
  evidence?: EvidenceRef
  projectId?: string
  trigger?: HTMLElement | null
  onLocate?: (evidence: EvidenceRef) => void
  reading?: ReadingExcerpt
  intent?: 'details' | 'locate'
}
export interface ReadingDrawerPosition {
  contextOpen: boolean
  technicalOpen: boolean
  scrollTop: number
}
export interface EvidenceContextValue {
  seed: (items: readonly EvidenceRef[]) => void
  open: (request: EvidenceOpenRequest) => void
  close: () => void
  releaseReading: (identity: string, evidenceId: string) => void
  activeReadingTrigger?: string
}
export interface EvidenceDrawerState {
  request: EvidenceOpenRequest
  evidence?: EvidenceRef
  paper?: PaperView
  error?: unknown
  unavailable?: string
  loading: boolean
  position?: ReadingDrawerPosition
}
const EvidenceContext = createContext<EvidenceContextValue | null>(null)

function sourceUnavailable(evidence: EvidenceRef, paper: PaperView, projectId?: string): string | undefined {
  if (paper.paper_id !== evidence.source_id) return '来源论文不匹配，无法定位原文'
  if (projectId && paper.project_id !== projectId) return '来源论文不属于当前项目，无法定位原文'
  if (evidence.source_level !== 'full_text') return undefined
  if (!buildEvidenceReaderPath(evidence)) return '全文证据缺少有效定位信息，无法定位原文'
  const version = paper.versions.find(item => item.document_version_id === evidence.document_version_id && item.paper_id === evidence.source_id)
  if (!version || version.status === 'deleted' || version.status === 'failed') return '指定版本不可用，无法定位原文'
  if (version.page_count != null && evidence.page_index! >= version.page_count) return '证据页码超出指定版本范围，无法定位原文'
  return undefined
}

export function EvidenceProvider({ children }: { children: ReactNode }) {
  const cache = useRef(new EvidenceCache())
  const sequence = useRef(0)
  const active = useRef<EvidenceOpenRequest | null>(null)
  const restoreFocus = useRef<EvidenceOpenRequest | null>(null)
  const [state, setState] = useState<EvidenceDrawerState | null>(null)
  const navigate = useNavigate()
  const location = useLocation()
  const route = useRef(location.key)
  const currentRead = useRef<AbortController | null>(null)
  const returnTo = useRef<{
    entry: string; triggerKey: string; triggerTop: number; request: EvidenceOpenRequest; position?: ReadingDrawerPosition
  } | null>(null)
  const sourcePosition = useRef<{ top: number; triggerKey?: string }>({ top: 0 })
  const seed = useCallback((items: readonly EvidenceRef[]) => cache.current.seed(items), [])
  const close = useCallback(() => {
    const request = active.current
    currentRead.current?.abort()
    active.current = null
    sequence.current++
    setState(null)
    if (request) restoreFocus.current = request
  }, [])
  const releaseReading = useCallback((identity: string, evidenceId: string) => {
    if (active.current?.reading?.identity === identity && active.current.evidenceId === evidenceId) {
      // StrictMode replays mount effects with the same button still in place.
      const trigger = active.current.trigger
      if (trigger?.isConnected && trigger.dataset.readingEvidenceKey === sourcePosition.current.triggerKey) return
      close()
      restoreFocus.current = null
    }
  }, [close])
  // Restore after the modal unmounts: its focus guard and inert background must
  // be removed before an outside trigger can receive focus in a real browser.
  useEffect(() => {
    if (state || !restoreFocus.current) return
    const request = restoreFocus.current
    restoreFocus.current = null
    const fallback = Array.from(document.querySelectorAll<HTMLElement>('button[aria-controls="workspace-navigation"], main button, main a, main h1, button, a[href]'))
      .find(item => !item.closest('[hidden], [inert], .evidence-drawer') && !item.matches(':disabled'))
    const target = request.trigger?.isConnected ? request.trigger : fallback
    if (target) {
      if (!target.matches('button,a,input,select,textarea,[tabindex]')) target.tabIndex = -1
      target.focus()
    }
  }, [state])
  const locate = useCallback((result: EvidenceDrawerState, position?: ReadingDrawerPosition) => {
    const { request, evidence } = result
    if (!evidence || result.loading || result.error || result.unavailable || !result.paper) return
    const path = buildEvidenceReaderPath(evidence)
    if (!path) return
    const quoteStart = request.reading ? excerptOffset(evidence.quote, request.reading) : null
    if (request.reading && quoteStart == null) return
    const { triggerKey, top: triggerTop } = sourcePosition.current
    if ((request.reading || tableLocator(evidence)) && triggerKey) {
      returnTo.current = { entry: route.current, triggerTop, triggerKey,
        request: { ...request, trigger: null }, position }
    }
    close()
    restoreFocus.current = null
    if (request.onLocate) request.onLocate(evidence)
    else if (tableLocator(evidence)) navigate(path,{state:{tableEvidenceReturn:true}})
    else if (request.reading) navigate(path, { state: { readingQuote: {
      evidenceId: evidence.evidence_id, quote: request.reading.quote, quoteStart,
    } } })
    else navigate(path)
  }, [close, navigate])
  const open = useCallback((request: EvidenceOpenRequest, position?: ReadingDrawerPosition) => {
    currentRead.current?.abort()
    const controller = new AbortController()
    currentRead.current = controller
    sourcePosition.current = { top: request.trigger?.getBoundingClientRect().top ?? 0,
      triggerKey: request.trigger?.dataset.readingEvidenceKey }
    if (!request.reading && request.evidence?.evidence_id === request.evidenceId) cache.current.seed([request.evidence])
    const generation = ++sequence.current
    active.current = request
    const pinned = !!request.reading || !!tableLocator(request.evidence)
    const saved = pinned ? request.evidence : undefined
    if (request.intent !== 'locate') setState({ request, evidence: saved, loading: true, position })
    else setState(null)
    void (async () => {
      let evidence: EvidenceRef | undefined
      try {
        evidence = pinned ? await getEvidence(request.evidenceId, controller.signal) : await cache.current.resolve(request.evidenceId)
        if (sequence.current !== generation) return
        if (pinned && (!saved || !sameEvidenceSource(saved, evidence) || (request.reading && excerptOffset(evidence.quote, request.reading) == null))) {
          setState({ request, evidence: saved, loading: false, unavailable: '当前原文与本次精读保存的版本或引句不一致，无法定位。', position })
          return
        }
        if (pinned && saved) evidence = { ...evidence, support_status: saved.support_status }
        if (request.intent !== 'locate') setState({ request, evidence, loading: true, position })
        if (!evidence.source_id?.trim()) throw new Error('证据来源不可用')
        const paper = pinned ? await getPaper(evidence.source_id, controller.signal) : await cache.current.source(evidence.source_id)
        if (sequence.current !== generation) return
        const result = { request, evidence, paper, loading: false, unavailable: sourceUnavailable(evidence, paper, request.projectId), position }
        if (request.intent === 'locate' && !result.unavailable && buildEvidenceReaderPath(evidence)) locate(result)
        else setState(result)
      } catch (error) {
        if (sequence.current === generation) setState({ request, evidence: saved ?? evidence, error, loading: false, position })
      }
    })()
  }, [locate])
  useEffect(() => {
    if (route.current === location.key) return
    route.current = location.key
    close()
    const bookmark = returnTo.current
    if (!bookmark || bookmark.entry !== location.key) return
    const restore = () => {
      const trigger = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-reading-evidence-key]'))
        .find(item => item.dataset.readingEvidenceKey === bookmark.triggerKey)
      // Section names arrive after the cards and can reflow earlier findings on mobile.
      if (!trigger || trigger.closest('.reading-report[aria-busy="true"]')) return false
      returnTo.current = null
      // A secondary source may live in a disclosure that just remounted.
      for (let element = trigger.parentElement; element; element = element.parentElement) {
        if (element instanceof HTMLDetailsElement) element.open = true
      }
      const delta = trigger.getBoundingClientRect().top - bookmark.triggerTop
      if (Math.abs(delta) > 1) window.scrollBy(0, delta)
      trigger.focus({ preventScroll: true })
      if (bookmark.position) open({ ...bookmark.request, trigger, intent: 'details' }, bookmark.position)
      return true
    }
    if (restore()) return
    const observer = new MutationObserver(() => { if (restore()) observer.disconnect() })
    observer.observe(document.body, { childList: true, subtree: true, attributeFilter: ['aria-busy'] })
    return () => observer.disconnect()
  }, [location.key, close, open])
  useEffect(() => () => { sequence.current++; currentRead.current?.abort(); active.current = null }, [])
  const activeReadingTrigger = state?.request.trigger?.dataset.readingEvidenceKey
  const value = useMemo(() => ({ seed, open, close, releaseReading, activeReadingTrigger }), [seed, open, close, releaseReading, activeReadingTrigger])
  return <EvidenceContext.Provider value={value}>{children}{state && <EvidenceDrawer state={state} onClose={close}
    onRetry={() => open(state.request, state.position)} onLocate={position => locate(state, position)} />}</EvidenceContext.Provider>
}

export function useEvidence(): EvidenceContextValue {
  const value = useContext(EvidenceContext)
  if (!value) throw new Error('EvidenceLink must be inside EvidenceProvider')
  return value
}
