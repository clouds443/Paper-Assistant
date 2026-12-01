import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import type { EvidenceRef } from '../../api/endpoints'
import type { SavedReaderTurn } from '../../api/readerTurns'
import { regenerateReaderAnswer } from '../../api/runs'
import { OperationError } from '../runs/RunViews'
import { useRunController } from '../runs/useRunController'
import { ReaderChatReply } from './ReaderChatReply'
import { useDockGeometry } from './ReaderChatDock'
import type { ReaderTurn } from './readerChatSession'

const ignoreSummary = () => {}

/** Opening a saved answer must not select a new parent in the user's active chat. */
export function LinkedReaderAnswer({saved, onEvidence}: {saved: SavedReaderTurn; onEvidence: (ref: EvidenceRef) => void}) {
  const navigate = useNavigate()
  const {spacer, frame} = useDockGeometry()
  const [trailOpen, setTrailOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<unknown>(null)
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  const controller = useRunController({projectId:saved.project_id, runId:saved.run_id, rehydrate:false,
    createSlot:'reader.history:' + saved.run_id, isolatedActive:true})
  const detail = controller.run?.task_type === 'research.question' && controller.runVerified ? controller.run : null
  const turn: ReaderTurn = {runId:saved.run_id, question:saved.question, mode:saved.mode, pageIndex:saved.page_index,
    status:detail?.status ?? saved.status, errorCode:detail?.error?.code ?? saved.error_code ?? undefined,
    error:detail?.error?.message, trailOpen, recall:saved.recall ?? [], clarification:saved.clarification}
  const reader = '/papers/' + encodeURIComponent(saved.paper_id)
  const current = new URLSearchParams({version:saved.document_version_id,page:String(saved.page_index + 1)})

  async function regenerate() {
    if (pending.current || !detail || detail.status !== 'failed' || detail.error?.code !== 'ANSWER_FORMAT_INVALID') return
    const abort = new AbortController()
    pending.current = abort
    setBusy(true)
    setFailure(null)
    try {
      const next = await regenerateReaderAnswer(saved.run_id, abort.signal)
      if (abort.signal.aborted) return
      if (!next.run_id || next.run_id === saved.run_id || next.project_id !== saved.project_id || next.task_type !== 'research.question') {
        throw new Error('重新生成的回执与原任务不匹配。')
      }
      navigate({pathname:reader, search:new URLSearchParams({version:saved.document_version_id,run:next.run_id}).toString()})
    } catch (error) {
      if (!abort.signal.aborted) {
        pending.current = null
        setBusy(false)
        setFailure(error)
      }
    }
  }
  return <div ref={spacer} className="reader-chat">
    <section ref={frame} className="reader-chat__frame" aria-label="历史回答">
      <div className="reader-chat__shell">
        <header className="reader-linked-heading"><strong>历史回答</strong><Link to={reader + '?' + current}>返回当前对话</Link></header>
        <div className="reader-chat__history" role="region" aria-label="历史问答记录" tabIndex={0}>
          <ReaderChatReply turn={turn} project={saved.project_id} sequence={Math.max(detail?.last_event_seq ?? 0, controller.events.at(-1)?.seq ?? 0)}
            verified={!!detail} active currentRun={detail} currentSteps={controller.steps} events={controller.events}
            readError={controller.operations.read.error} refreshRun={controller.refresh} toggleTrail={() => setTrailOpen(!trailOpen)}
            rememberSummary={ignoreSummary} onEvidence={onEvidence} canRetry={!busy && !!detail} canReplay={false}
            version={saved.document_version_id} regenerate={() => void regenerate()} regenerated={false}/>
          <OperationError error={failure} label="重新生成回答失败"/>
          {controller.operations.read.error != null && <div><OperationError error={controller.operations.read.error} label="读取历史回答失败"/>
            <button className="button" type="button" onClick={() => void controller.refresh()}>重新读取回答</button></div>}
          {controller.operations.sse.error != null && <div><OperationError error={controller.operations.sse.error} label="回答进度连接中断"/>
            <button className="button" type="button" onClick={() => void controller.retrySse()}>重连回答进度</button></div>}
        </div>
      </div>
    </section>
  </div>
}
