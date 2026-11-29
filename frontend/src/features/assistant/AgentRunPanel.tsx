import { TaskCreateForm } from '../runs/TaskCreateForm'
import { useRunController } from '../runs/useRunController'
import { RunControls, RunFacts } from '../runs/RunViews'

/** Reader quick entry uses the same durable controller as task list and detail. */
export function AgentRunPanel({ projectId, paperIds, version }: { projectId: string; paperIds: string[]; version?: string }) {
  const controller = useRunController({ projectId })
  return <section className="panel"><h2>Agent 任务</h2>
    <p className="hint">提交后任务在 worker 中执行，关闭页面不会中断；需要补充信息时可以恢复。</p>
    <TaskCreateForm controller={controller} fixedPaperIds={paperIds} fixedVersion={version} />
    <RunControls controller={controller} /><RunFacts controller={controller} />
  </section>
}
