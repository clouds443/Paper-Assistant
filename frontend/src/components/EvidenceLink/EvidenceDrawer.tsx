import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { toDisplayError } from '../../api/client'
import type { EvidenceDrawerState, ReadingDrawerPosition } from './EvidenceProvider'
import { buildEvidenceReaderPath } from './evidenceRoute'
import {TableEvidence} from './TableEvidence'
import {EquationFigure} from './EquationFigure'
import {tableLocator} from '../../api/tableLocator'
import { excerptOffset } from './readingEvidence'

export function EvidenceDrawer({ state, onClose, onRetry, onLocate }: {
  state: EvidenceDrawerState; onClose: () => void; onRetry: () => void; onLocate: (position?: ReadingDrawerPosition) => void
}) {
  const [narrow, setNarrow] = useState(() => window.matchMedia?.('(max-width: 700px)').matches ?? false)
  const panel = useRef<HTMLElement>(null)
  const host = useRef<HTMLDivElement>(null)
  const closeButton = useRef<HTMLButtonElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const context = useRef<HTMLDetailsElement>(null)
  const technical = useRef<HTMLDetailsElement>(null)
  const titleId = useId()
  useEffect(() => {
    const media = window.matchMedia?.('(max-width: 700px)')
    if (!media) return
    const change = () => setNarrow(media.matches)
    media.addEventListener('change', change)
    return () => media.removeEventListener('change', change)
  }, [])
  useEffect(() => {
    if (narrow || state.request.reading) closeButton.current?.focus({ preventScroll: true })
    const focusables = () => Array.from(panel.current?.querySelectorAll<HTMLElement>('button:not([disabled]),a[href],summary,[tabindex="0"]') ?? [])
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onClose(); return }
      if (!narrow || event.key !== 'Tab') return
      const controls = focusables(); const first = controls[0]; const last = controls.at(-1)
      if (!panel.current?.contains(document.activeElement) || (event.shiftKey && document.activeElement === first)) { event.preventDefault(); (event.shiftKey ? last : first)?.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
    }
    const focusin = (event: FocusEvent) => {
      if (narrow && !panel.current?.contains(event.target as Node)) closeButton.current?.focus()
    }
    document.addEventListener('keydown', keydown)
    document.addEventListener('focusin', focusin)
    const oldOverflow = document.body.style.overflow
    const siblings = narrow ? Array.from(document.body.children).filter(item => item !== host.current) : []
    const previousInert = siblings.map(item => item.hasAttribute('inert'))
    if (narrow) { document.body.style.overflow = 'hidden'; siblings.forEach(item => item.setAttribute('inert', '')) }
    return () => {
      document.removeEventListener('keydown', keydown); document.removeEventListener('focusin', focusin)
      if (narrow) { document.body.style.overflow = oldOverflow; siblings.forEach((item, i) => { if (!previousInert[i]) item.removeAttribute('inert') }) }
    }
  }, [narrow, onClose, state.request])
  useEffect(() => {
    const position = state.position
    if (!position || state.loading) return
    if (context.current) context.current.open = position.contextOpen
    if (technical.current) technical.current.open = position.technicalOpen
    if (content.current) content.current.scrollTop = position.scrollTop
  }, [state.position, state.loading])
  const { evidence, paper, error, loading, unavailable } = state
  const displayError = error ? toDisplayError(error) : null
  const canLocate = !!evidence && !!paper && !loading && !error && !unavailable && !!buildEvidenceReaderPath(evidence)
  const scope = evidence ? { full_text: '论文正文', abstract: '摘要', metadata: '元数据', user_data: '用户资料' }[evidence.source_level] : ''
  const support = evidence ? { supports: '已关联原文', partial: '部分支持', contradicts: '存在冲突', unverified: '尚未核实' }[evidence.support_status] : ''
  const table = tableLocator(evidence)
  const reading = state.request.reading
  const chars = evidence && reading ? Array.from(evidence.quote) : []
  const offset = evidence && reading ? excerptOffset(evidence.quote, reading) : null
  const readingPosition = () => ({ contextOpen: !!context.current?.open, technicalOpen: !!technical.current?.open, scrollTop: content.current?.scrollTop ?? 0 })
  return createPortal(<div ref={host} className={`evidence-layer${narrow ? ' evidence-layer--modal' : ''}`}>
    {narrow && <div className="evidence-backdrop" onClick={onClose} />}
    <aside ref={panel} className={`evidence-drawer${reading || table ? ' evidence-drawer--reading' : ''}`} role={narrow ? 'dialog' : 'complementary'} aria-modal={narrow ? true : undefined} aria-labelledby={titleId} aria-busy={loading}>
      <header className="evidence-drawer__header"><h2 id={titleId}>原文证据</h2><button ref={closeButton} type="button" className="button" onClick={onClose} aria-label="关闭证据">关闭</button></header>
      <div ref={content} className="evidence-drawer__body" key={JSON.stringify([reading?.identity, state.request.evidenceId])}>
      {reading && <section className="evidence-drawer__claim"><h3>当前结论</h3><p>{reading.claimText}</p></section>}
      {loading && <p role="status">正在解析证据…</p>}
      {paper && <h3>{paper.title || '来源论文未提供标题'}</h3>}
      {evidence && <><p className="evidence-drawer__meta"><span>证据来源：{scope}</span>{evidence.source_level === 'full_text' && evidence.page_index != null && Number.isInteger(evidence.page_index) && evidence.page_index >= 0 && <span>第 {evidence.page_index + 1} 页</span>}<span>{support}</span></p>
        {table && <TableEvidence evidence={evidence}/>}
        {evidence.equation_locator && <EquationFigure key={evidence.evidence_id} evidence={evidence}/>}
        {reading && offset != null ? <>
          <h3 className="evidence-drawer__quote-label">关键原句</h3><blockquote>{reading.quote}</blockquote>
          <details ref={context} className="evidence-drawer__context"><summary>完整上下文</summary><p>{chars.slice(0, offset).join('')}<mark>{reading.quote}</mark>{chars.slice(offset + Array.from(reading.quote).length).join('')}</p></details>
        </> : !evidence.equation_locator && <blockquote>{evidence.quote}</blockquote>}
        {evidence.source_level !== 'full_text' && <p>此证据来自{scope}，无 PDF 定位坐标。</p>}
        {evidence.support_status === 'partial' && <p>原文仅提供部分支持，请结合上下文核查。</p>}
      </>}
      {displayError && <div role="alert"><h3>证据无法解析</h3><p>{displayError.message}</p><code>{displayError.code}</code>{displayError.retryable && <p><button type="button" className="button" onClick={onRetry}>重试</button></p>}</div>}
      {unavailable && <p role="alert">{unavailable}</p>}
      {!reading && !table && canLocate && <button type="button" className="button button--primary" onClick={() => onLocate()}>查看原文</button>}
      {evidence && <details ref={technical} className="evidence-drawer__details"><summary>技术详情</summary><dl><dt>证据 ID</dt><dd>{evidence.evidence_id}</dd><dt>来源 ID</dt><dd>{evidence.source_id}</dd><dt>文档版本</dt><dd>{evidence.document_version_id ?? '无'}</dd><dt>原文块</dt><dd>{evidence.block_id ?? '无'}</dd><dt>字符范围</dt><dd>{evidence.start_char ?? '无'} – {evidence.end_char ?? '无'}</dd></dl></details>}
      </div>
      {(reading || table) && canLocate && <footer className="evidence-drawer__footer"><button type="button" className="button button--primary" onClick={() => onLocate(readingPosition())}>{table?.precision==='cell'?'跳到单元格':table?.precision==='caption'?'定位表注':table?'打开表格原页':'定位原文'}</button></footer>}
    </aside>
  </div>, document.body)
}
