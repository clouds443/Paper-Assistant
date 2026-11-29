import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useRunController } from '../runs/useRunController'
import { OperationError, RunControls } from '../runs/RunViews'

export function CitationAgentAction({ projectId, paperId, versionId, snapshotId, mentionId }: {
  projectId: string; paperId: string; versionId: string; snapshotId: string; mentionId: string
}) {
  const controller = useRunController({ projectId })
  const [follow, setFollow] = useState(false)
  const busy = controller.operations.create.busy
  return <section aria-label="Agent 引用任务">
    <label><input type="checkbox" checked={follow} onChange={event => setFollow(event.target.checked)} />
      允许沿当前项目引用继续读取</label>
    <button type="button" className="button" disabled={busy || !!controller.pendingCreate || !!controller.storageError}
      onClick={() => void controller.create({
        task_type: 'citation.navigate', message: '查看此引用的上下文、参考文献和阅读入口',
        paper_ids: [paperId], dataset_ids: [], options: { citation_recipe: {
          version: '1', paper_id: paperId, document_version_id: versionId,
          snapshot_id: snapshotId, follow_mode: follow ? 'project_citations' : 'selected_only',
          request: { operation: 'resolve', selector: { kind: 'mention', mention_id: mentionId },
            include_paragraph: true },
        } },
      })}>{busy ? '提交中…' : '让 Agent 查看此引用'}</button>
    <OperationError error={controller.operations.create.error} label="创建引用任务失败" />
    <OperationError error={controller.storageError} label="无法保存可靠重试记录" />
    {controller.pendingCreate && <div role="status"><p>任务创建结果待确认，重试保留原始引用与授权选择。</p>
      <button type="button" className="button" disabled={busy} onClick={() => void controller.retryCreate()}>重试原引用任务</button>
      <button type="button" className="button" disabled={busy} onClick={controller.newTask}>明确开始新任务</button>
    </div>}
    {controller.run?.task_type === 'citation.navigate' && <RunControls controller={controller} />}
    {controller.createReceipt?.projectId === projectId && <Link className="button"
      to={'/projects/'+encodeURIComponent(projectId)+'/runs/'+encodeURIComponent(controller.createReceipt.runId)}>查看 Agent 引用结果</Link>}
  </section>
}
