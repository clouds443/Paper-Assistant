import { useEffect, useRef, useState } from 'react'
import { getPublicationEvidence, type EvidenceRef, type OcrPublication } from '../../api/endpoints'

type Props = {
  publication: OcrPublication
  downloadUrl: string
  pageIndex: number
  search: string
  setSearch: (value: string) => void
  match: number
  count: number
  setMatch: (value: number) => void
  onOriginal: () => void
  onEvidence: (evidence: EvidenceRef) => void
  onError: (error: unknown) => void
}

export function PageTextSearch({ label, search, setSearch, match, count, setMatch }: Pick<Props,
  'search' | 'setSearch' | 'match' | 'count' | 'setMatch'> & {label: string}) {
  return <>
    <label>{label} <input type="search" className="input" value={search} onChange={event => setSearch(event.target.value)} /></label>
    {search.trim() && <output aria-live="polite">{count ? `${Math.min(match + 1, count)} / ${count}` : '本页无匹配'}</output>}
    <button type="button" className="button" disabled={count < 2} onClick={() => setMatch((match + count - 1) % count)}>上一处匹配</button>
    <button type="button" className="button" disabled={count < 2} onClick={() => setMatch((match + 1) % count)}>下一处匹配</button>
  </>
}

export function OcrReaderTools({ publication, downloadUrl, pageIndex, search, setSearch,
  match, count, setMatch, onOriginal, onEvidence, onError }: Props) {
  const request = useRef<AbortController | null>(null)
  const [locating, setLocating] = useState(false)
  useEffect(() => () => request.current?.abort(), [])
  const page = publication.revision.pages.find(item => item.page_index === pageIndex)
  const regions = [
    ...(page?.native_blocks ?? []).map((record, index) => ({ record, id: `native:${index}` })),
    ...(page?.ocr_regions ?? []).map((record, index) => ({ record, id: `ocr:${index}` })),
  ].filter(({ record }) => record.text?.trim())

  async function locate(blockId: string) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    onError(null)
    setLocating(true)
    try {
      const evidence = await getPublicationEvidence(publication.paper_id, publication.manifest_artifact_id, pageIndex, blockId, controller.signal)
      if (!controller.signal.aborted) onEvidence(evidence)
    } catch (error) {
      if (!controller.signal.aborted) onError(error)
    } finally {
      if (!controller.signal.aborted) setLocating(false)
    }
  }

  return <section className="ocr-reader-tools" aria-label="原文（OCR 文字层）">
    <div className="row">
      <PageTextSearch label="搜索 OCR PDF" {...{search, setSearch, match, count, setMatch}} />
      <a className="button" href={downloadUrl} download="ocr-source.pdf">下载 OCR PDF</a>
      <button type="button" className="button" onClick={onOriginal}>查看原始 PDF</button>
    </div>
    <details>
      <summary>OCR 文字与定位</summary>
      {regions.length ? <ol>{regions.map(({ record, id }) => <li key={id}>
        <span>{record.text}</span>{record.bbox && <button type="button" className="button" disabled={locating} onClick={() => void locate(id)}>定位 OCR 证据</button>}
      </li>)}</ol> : <p className="hint">当前页没有此发布的可定位文字。</p>}
    </details>
  </section>
}
