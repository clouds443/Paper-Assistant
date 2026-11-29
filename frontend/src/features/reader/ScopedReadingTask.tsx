import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useRunController } from '../runs/useRunController'
import { OperationError, RunControls } from '../runs/RunViews'
import { RunResultPanel } from '../runs/RunResultPanel'
import { useEffect } from 'react'
import type { TranslationCheckpoint } from './translationArtifacts'

const checkpointStops: Record<string, string> = {
  call_budget:'已达到本次模型调用上限。', batch_budget:'已达到本次翻译批次上限。',
  provider_error:'上次模型服务中断。', missing_author_names:'作者姓氏仍待音译。',
  missing_units:'部分单元尚未获得合格译文。', needs_ocr:'部分页面需要文字识别。',
  layout_error:'译文已保存，PDF 排版待重试。', layout_unsupported:'该 PDF 的页面几何暂不支持排版。',
  needs_source_regions:'部分扫描页需要核对图表边界和正文。', no_translatable_text:'此版本缺少可翻译的正文。',
}

export function ScopedReadingTask({ project, paper, version, page, translation, checkpoint, onTranslationFinished }: {
  project: string; paper: string; version: string; page: number; translation?: boolean
  checkpoint?: TranslationCheckpoint|null; onTranslationFinished?: () => void
}) {
  const location = useLocation()
  const navigate = useNavigate()
  const restoredId = !translation && typeof location.state?.readingRunId === 'string'
    ? location.state.readingRunId : undefined
  const controller = useRunController({ projectId: project, runId: restoredId, rehydrate: false })
  const { createReceipt, run, runVerified } = controller
  const input = run?.accepted_input
  const matchesPage = run?.task_type === 'deep_read' && input?.paper_ids?.length === 1 && input.paper_ids[0] === paper
    && input.document_version_id === version && input.scope?.kind === 'pages'
    && input.scope.start_page_index === page && input.scope.end_page_index === page
  const ownRun = runVerified && run && (createReceipt?.runId === run.run_id || (restoredId === run.run_id && matchesPage))
  const restoring = Boolean(restoredId && !runVerified && !controller.operations.read.error)
  useEffect(() => {
    if (translation || !createReceipt || createReceipt.runId === restoredId) return
    navigate({ pathname: location.pathname, search: location.search }, {
      replace: true, state: { ...location.state, readingRunId: createReceipt.runId },
    })
  }, [translation, createReceipt, restoredId, location, navigate])
  const finished = ownRun && translation && ['succeeded','partial'].includes(run.status) ? run.run_id : null
  useEffect(() => { if (finished) onTranslationFinished?.() }, [finished, onTranslationFinished])
  const label = translation ? (checkpoint ? '继续生成中文 PDF' : '生成全文中文 PDF') : `精读第 ${page + 1} 页`
  return <section className="panel reading-action">
    <h2>{translation ? '中文译本' : '本页精读'}</h2>
    {checkpoint ? <div aria-label="已保存的全文翻译进度">
      <p>已翻译 {checkpoint.translated_units} / {checkpoint.total_units} 个单元，剩余 {checkpoint.total_units - checkpoint.translated_units} 个。</p>
      {checkpoint.pending_page_indices.length > 0 && <p>待译原文页：第 {checkpoint.pending_page_indices.map(n => n + 1).join('、')} 页</p>}
      {checkpoint.reasons.length ? <ul aria-label="待译原因">{checkpoint.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
        : checkpointStops[checkpoint.stop_reason] && <p>{checkpointStops[checkpoint.stop_reason]}</p>}
      <p className="hint">继续翻译将复用已保存的译文，并按需调用模型。</p>
    </div> : <p className="hint">{translation ? '翻译范围为当前版本全文；生成译文将调用模型。' : `仅分析当前版本第 ${page + 1} 页，并标明证据和限制。此操作会调用模型。`}</p>}
    <button type="button" className="button button--primary" disabled={restoring || controller.operations.create.busy || !!controller.pendingCreate || !!controller.storageError || !!(ownRun && !['succeeded','failed','partial','cancelled'].includes(run.status))}
      onClick={() => void controller.create({ task_type: translation ? 'translate' : 'deep_read', message: label,
        paper_ids: [paper], dataset_ids: [], options: {document_version_id: version,
          scope: translation ? { kind:'document' } : { kind:'pages', start_page_index:page, end_page_index:page } } })}>{label}</button>
    {!translation && <Link className="button" to={'/projects/'+encodeURIComponent(project)+'/runs/new?'+new URLSearchParams({
      task:'deep_read',paper,version,reading_mode:'full_document',
    })}>发起全文精读</Link>}
    {controller.pendingCreate && <p role="status">上一次提交尚待确认。<button className="button" onClick={() => void controller.retryCreate()}>重试原提交</button></p>}
    <OperationError error={controller.storageError || controller.operations.create.error} label="提交失败" />
    {restoring && <p role="status">正在恢复本页精读任务…</p>}
    {restoredId && runVerified && !ownRun && <p role="status">已保存的任务与当前论文、版本或页码不符。</p>}
    {restoredId && !ownRun && <OperationError error={controller.operations.read.error} label="恢复精读结果失败" />}
    {ownRun && <><RunControls controller={controller}/><Link to={`/runs/${encodeURIComponent(run.run_id)}`}>查看任务进度与用量</Link>
      {!translation && <RunResultPanel controller={controller} />}</>}
  </section>
}
