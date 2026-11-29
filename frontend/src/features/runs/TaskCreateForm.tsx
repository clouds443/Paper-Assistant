import { useEffect, useRef, useState } from 'react'

import type { PaperSummary } from '../../api/endpoints'
import { MESSAGE_PRESETS, TASK_TYPES } from './runLabels'
import { OperationError } from './RunViews'
import type { RunController } from './useRunController'

/**
 * The one task-creation surface, shared by the dedicated create page and the
 * reader's quick entry. Papers are chosen from the project instead of typed as IDs.
 */
export function TaskCreateForm({
  controller,
  papers = [],
  papersLoading = false,
  preselect = [],
  fixedPaperIds,
  fixedVersion,
  readerVersion,
  initialFullDocument = false,
  initialTaskType,
  onSubmitted,
}: {
  controller: RunController
  papers?: PaperSummary[]
  papersLoading?: boolean
  preselect?: string[]
  /** Reader mode: the selection is already fixed to the open paper. */
  fixedPaperIds?: string[]
  fixedVersion?: string
  readerVersion?: {paper:string;version:string}
  initialFullDocument?: boolean
  initialTaskType?: string
  onSubmitted?: (runId: string) => void
}) {
  const fixed = fixedPaperIds !== undefined
  const startingType = TASK_TYPES.some(option => option.value === initialTaskType) ? initialTaskType! : 'deep_read'
  const [taskType, setTaskType] = useState(startingType)
  const [message, setMessage] = useState('')
  const [readingMode,setReadingMode] = useState(initialFullDocument ? 'full_document' : 'standard')
  const [query, setQuery] = useState('')
  const [unlimited, setUnlimited] = useState(false)
  const [selected, setSelected] = useState<string[]>(() =>
    fixed ? [...fixedPaperIds] : [...preselect],
  )
  const busy = controller.operations.create.busy
  const notified = useRef<string | null>(null)

  useEffect(() => {
    const runId = controller.createReceipt?.runId
    if (runId && notified.current !== runId) {
      notified.current = runId
      onSubmitted?.(runId)
    }
  }, [controller.createReceipt, onSubmitted])

  const togglePaper = (paperId: string) => {
    setUnlimited(false)
    setSelected(current => current.includes(paperId)
      ? current.filter(id => id !== paperId)
      : [...current, paperId])
  }

  const matching = papers.filter(paper => paper.title.toLocaleLowerCase().includes(query.toLocaleLowerCase()))
  const versions=papers.find(paper=>paper.paper_id===selected[0])?.versions ?? []
  const readerSelected = !!readerVersion && selected.includes(readerVersion.paper)
  const pinVersion = readerSelected && taskType !== 'screen'
  const chosenVersion = fixed ? fixedVersion : readerSelected
    ? versions.find(v=>v.document_version_id===readerVersion.version && ['parsed','ready','partial'].includes(v.status))?.document_version_id
    : versions[0]?.document_version_id
  const full = taskType==='deep_read' && readingMode==='full_document'
  const selectionReady = fixed || unlimited || (!papersLoading && selected.every(id => papers.some(paper => paper.paper_id === id)))
  const canSubmit = selectionReady && (!(full || pinVersion) || (!unlimited && selected.length===1 && !!chosenVersion)) && !busy && !controller.pendingCreate && !controller.storageError
    && !!message.trim() && (fixed ? selected.length > 0 : unlimited || selected.length > 0)

  const submit = () => {
    if (!canSubmit) return
    void controller.create({
      task_type: taskType,
      message: message.trim(),
      paper_ids: fixed ? [...selected] : unlimited ? [] : [...selected],
      dataset_ids: [],
      options: full ? {scope:{kind:'document'},reading_mode:'full_document',document_version_id:chosenVersion}
        : pinVersion ? {document_version_id:chosenVersion} : {},
    })
  }

  return (
    <section className="task-form" aria-label="发起任务">
      <p className="hint">任务交给后台执行，关闭页面不会中断；模型类任务会产生费用，完成后可在任务中心与任务详情查看结果。</p>

      <fieldset className="task-step">
        <legend>① 选择论文</legend>
        {fixed ? (
          <p className="hint">已限定为当前论文（{selected.length} 篇）。</p>
        ) : (
          <>
            <label className="task-search">
              搜索论文
              <input className="input" value={query} onChange={event => setQuery(event.target.value)} />
            </label>
            {papersLoading ? <p role="status">正在加载项目论文…</p> : null}
            {!papersLoading && !papers.length ? <p className="hint">项目中还没有已解析的论文；先上传并等待解析完成。</p> : null}
            {papers.length ? (
              <ul className="paper-picker">
                {matching.map(paper => (
                  <li key={paper.paper_id}>
                    <label>
                      <input
                        type="checkbox"
                        checked={selected.includes(paper.paper_id)}
                        disabled={unlimited}
                        onChange={() => togglePaper(paper.paper_id)}
                      />
                      <span>{paper.title}</span>
                      <small>{paper.year ?? '年份未知'} · {(paper.paper_id === readerVersion?.paper
                        ? paper.versions?.find(version => version.document_version_id === readerVersion.version)
                        : paper.versions?.[0])?.page_count ?? '未知'} 页</small>
                    </label>
                  </li>
                ))}
              </ul>
            ) : null}
            <label className="task-unlimited">
              <input
                type="checkbox"
                checked={unlimited}
                onChange={event => {
                  setUnlimited(event.target.checked)
                  if (event.target.checked) setSelected([])
                }}
              />
              不限定，由 Agent 自行选择论文
            </label>
            <p className="hint">
              {unlimited ? '将不限定论文范围。' : `已选 ${selected.length} 篇。`}
              {matching.length !== papers.length ? ` 当前搜索显示 ${matching.length} 篇。` : ''}
            </p>
            {pinVersion && !papersLoading && <p className="hint">
              {selected.length !== 1 ? '使用阅读器中的版本时，请单独选择该论文。'
                : chosenVersion ? '本任务将使用阅读器中打开的文档版本。' : '阅读器中打开的版本不可用，请返回阅读器选择可用版本。'}
            </p>}
          </>
        )}
      </fieldset>

      <fieldset className="task-step">
        <legend>② 选择任务</legend>
        <div className="task-types">
          {TASK_TYPES.map(option => (
            <label key={option.value} className={`task-type${taskType === option.value ? ' task-type--active' : ''}`}>
              <input
                type="radio"
                name="task-type"
                value={option.value}
                checked={taskType === option.value}
                onChange={() => setTaskType(option.value)}
              />
              <strong>{option.label}</strong>
              <span>{option.description}</span>
              <small>会调用模型</small>
            </label>
          ))}
        </div>
      </fieldset>

      {taskType==='deep_read' && <label className="task-search">精读范围
        <select className="input" value={readingMode} onChange={event=>setReadingMode(event.target.value)}>
          <option value="standard">快速精读（按要求选取原文）</option><option value="full_document">全文精读（逐批核验当前版本）</option>
        </select>{full && <small>{selected.length===1 && chosenVersion && !unlimited ? '当前版本的可解析正文将逐批处理，初始模型调用上限为 80 次。':'全文精读需要选择一篇有可用版本的论文。'}</small>}</label>}
      <fieldset className="task-step">
        <legend>③ 写要求</legend>
        <textarea
          className="input input--area"
          rows={3}
          aria-label="任务说明"
          placeholder="例如：逐节解释方法，并标出实验设置"
          value={message}
          onChange={event => setMessage(event.target.value)}
        />
        <div className="preset-row">
          {MESSAGE_PRESETS.map(preset => (
            <button key={preset} type="button" className="button button--tiny" onClick={() => setMessage(preset)}>
              {preset}
            </button>
          ))}
        </div>
      </fieldset>

      <div className="row">
        <button type="button" className="button button--primary" disabled={!canSubmit} onClick={submit}>
          {busy ? '提交中…' : '提交任务'}
        </button>
        <button
          type="button"
          className="button"
          disabled={busy}
          onClick={() => {
            setMessage('')
            setSelected(fixed ? [...fixedPaperIds] : [])
            setUnlimited(false)
            setQuery('')
            setTaskType(startingType)
            setReadingMode('standard')
            controller.newTask()
          }}
        >
          清空
        </button>
      </div>

      {controller.pendingCreate ? (
        <div role="status" className="task-pending">
          <p>创建结果待确认；重试会使用原始任务说明与操作身份，不会重复建任务。</p>
          <button type="button" className="button" disabled={busy} onClick={() => void controller.retryCreate()}>
            重试原创建
          </button>
        </div>
      ) : null}
      <OperationError error={controller.operations.create.error} label="创建失败" />
      {controller.storageError ? <OperationError error={controller.storageError} label="无法保存可靠重试记录" /> : null}
    </section>
  )
}
