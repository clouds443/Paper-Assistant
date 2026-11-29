import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { listPapers, type PaperView } from '../../api/endpoints'
import type { components } from '../../api/generated'
import { getRetrievalStatus, type RetrievalStatus } from '../../api/retrieval'
import { useRunController, type RunController } from '../runs/useRunController'
import { useCursorCollection } from '../library/useCursorCollection'
import { OperationError } from '../runs/RunViews'

export type Recipe = components['schemas']['DeliveryOptions']['delivery_recipe']
export function useDelivery(projectId: string) {
  const controller = useRunController({ projectId })
  const navigate = useNavigate()
  const routedReceipt = useRef(controller.createReceipt)
  useEffect(() => {
    const receipt = controller.createReceipt
    if (receipt && receipt !== routedReceipt.current && receipt.projectId === projectId
      && controller.runVerified && controller.run?.run_id === receipt.runId && controller.run.project_id === receipt.projectId) {
      routedReceipt.current = receipt
      navigate(`/runs/${encodeURIComponent(receipt.runId)}`)
    }
  }, [projectId, controller.createReceipt, controller.run, controller.runVerified, navigate])
  const submit = (recipe: Recipe, paperIds: string[]) => {
    void controller.create({ task_type: `delivery.${recipe.kind}`, message: recipe.kind === 'review' ? `生成综述：${recipe.topic}` : `生成 ${recipe.kind}`,
      paper_ids: paperIds, dataset_ids: [], options: { delivery_recipe: recipe } })
  }
  const retry = () => { void controller.retryCreate() }
  return { controller, submit, retry }
}

export function DeliveryPending({ controller, retry }: { controller: RunController; retry: () => void }) {
  return <>
    {controller.pendingCreate && <p role="status">原操作结果待确认；<button className="button" disabled={controller.operations.create.busy} onClick={retry}>重试原创建</button></p>}
    <OperationError error={controller.operations.create.error || controller.storageError} label="交付任务提交失败" />
    <button type="button" className="button button--tiny" disabled={controller.operations.create.busy} onClick={controller.newTask}>明确开始新任务</button>
  </>
}

function hasParsedVersion(paper: PaperView) {
  return paper.versions.some(version => version.status === 'parsed')
}

export function DeliveryComposer({ projectId, kind, delivery, onPapers }: {
  projectId: string; kind: 'review' | 'graph'; delivery: ReturnType<typeof useDelivery>; onPapers?: (papers: PaperView[]) => void
}) {
  const fetchPage = useCallback((signal: AbortSignal, cursor?: string) => listPapers(projectId, signal, { cursor }), [projectId])
  const { items: papers, cursor, loading, error: paperError, retry, more } = useCursorCollection(fetchPage)
  const [selected, setSelected] = useState<string[]>([]), [topic, setTopic] = useState('')
  const [index, setIndex] = useState<RetrievalStatus | null>(null)
  const [indexError, setIndexError] = useState<unknown>(null)
  const [indexRequest, setIndexRequest] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    setIndexError(null)
    void getRetrievalStatus(projectId, abort.signal).then(value => {
      if (value.project_id !== projectId) throw new Error('索引状态与当前项目不匹配')
      if (!abort.signal.aborted) setIndex(value)
    }).catch(caught => { if (!abort.signal.aborted) setIndexError(caught) })
    return () => abort.abort()
  }, [projectId, indexRequest])
  useEffect(() => { onPapers?.(papers) }, [papers, onPapers])

  const { controller } = delivery
  const minimumPapers = kind === 'review' ? 2 : 1
  const selectableCount = papers.filter(hasParsedVersion).length
  const overview = `/projects/${encodeURIComponent(projectId)}`
  return <section aria-label="生成设置">
    <h2>生成设置</h2>
    <p className="hint">生成会调用模型并消耗 token。请至少选择 {minimumPapers} 篇已解析的论文。</p>
    {indexError ? <>
      <OperationError error={indexError} label="读取索引状态失败" />
      <button type="button" className="button" onClick={() => setIndexRequest(value => value + 1)}>重新核对索引</button>
    </> : <p className="hint">{!index ? '正在核对索引状态…' : index.has_index
      ? `已发布索引：${index.chunk_count} 个文本块；提交时还会核对所选版本。`
      : <>尚无已发布索引。<Link to={`${overview}?section=index`}>去构建检索索引</Link></>}</p>}
    {kind === 'review' && <label>综述主题<input className="input" aria-label="综述主题" value={topic} onChange={event => setTopic(event.target.value)} /></label>}
    <fieldset><legend>选择论文（已加载 {papers.length} 篇，已选 {selected.length} 篇）</legend>
      {papers.map(paper => <label className="row" key={paper.paper_id}><input type="checkbox" checked={selected.includes(paper.paper_id)} disabled={!hasParsedVersion(paper)}
        onChange={event => setSelected(value => event.target.checked ? [...value, paper.paper_id] : value.filter(id => id !== paper.paper_id))} />{paper.title}</label>)}
      {loading && <p role="status">正在加载论文…</p>}
      {!loading && !paperError && !cursor && selectableCount < minimumPapers && <p>
        {papers.length ? `可选的已解析论文共 ${selectableCount} 篇。` : '项目中还没有论文。'}
        <Link to={`${overview}?section=upload`}>去上传论文</Link>
      </p>}
      <OperationError error={paperError} label="读取论文失败" />
      {paperError ? <button type="button" className="button" onClick={() => void retry()}>重试读取论文</button>
        : cursor && <button type="button" className="button" disabled={loading} onClick={() => void more()}>加载更多论文</button>}
    </fieldset>
    <button className="button" disabled={controller.operations.create.busy || !!controller.pendingCreate || !!controller.storageError || selected.length < minimumPapers || (kind === 'review' && (!topic.trim() || selected.length > 12))}
      onClick={() => delivery.submit(kind === 'review' ? { kind, version: '1', topic: topic.trim() } : { kind, version: '1' }, selected)}>{kind === 'review' ? '生成综述' : '生成图谱'}</button>
    <DeliveryPending controller={controller} retry={delivery.retry} />
  </section>
}
