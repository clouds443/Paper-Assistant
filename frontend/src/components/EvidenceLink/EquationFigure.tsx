import { useState } from 'react'
import type { EvidenceRef } from '../../api/endpoints'

export function EquationFigure({evidence, onLocate}: {evidence: EvidenceRef; onLocate?: () => void}) {
  const [large, setLarge] = useState(false)
  const [failed, setFailed] = useState(false)
  const loc = evidence.equation_locator
  if (!loc || evidence.page_index == null || !evidence.bbox) return null
  const caption = `第 ${evidence.page_index + 1} 页 · 式（${loc.label}）`
  return <figure className="equation-figure">
    <figcaption>
      {onLocate ? <button type="button" className="evidence-trigger" onClick={onLocate}>{caption}</button> : <strong>{caption}</strong>}
      {!failed && <button type="button" className="button" aria-pressed={large} onClick={() => setLarge(!large)}>{large ? '适合宽度' : '放大原式'}</button>}
    </figcaption>
    {failed ? <p role="status">原式预览加载失败，可打开原页核对。</p> :
      <div className="equation-figure__scroll" tabIndex={large ? 0 : undefined} aria-label={large ? '放大的原式，可横向滚动' : undefined}>
        <img className={large ? 'equation-figure__large' : undefined}
          src={`/api/v1/evidence/${encodeURIComponent(evidence.evidence_id)}/equation.png`}
          alt={loc.latex || `原文公式，${caption}`} onError={() => setFailed(true)}/>
      </div>}
    {loc.precision === 'region' && <small>已定位原式，部分符号仍需对照原图。</small>}
  </figure>
}
