import { useParams } from 'react-router-dom'
import { useRunController } from './useRunController'
import { RunControls, RunFacts } from './RunViews'
import { RunResultPanel } from './RunResultPanel'
import { DeliveryRunResults } from '../research/DeliveryRunResults'
import { CitationRunResults } from '../citations/CitationRunResults'
import { OcrPublicationLink } from './OcrPublicationLink'
import { ResearchDecisionTrail } from './ResearchDecisionTrail'
export function RunDetailPage() {
  const { runId, projectId } = useParams()
  const controller = useRunController({ runId, projectId })
  const run = controller.run
  const research = run?.run_id === runId && run?.task_type === 'research.question' ? run : null
  const sequence = research ? controller.events.reduce((last, event) =>
    event.event_type === 'research.decision' ? Math.max(last, event.seq) : last, research.last_event_seq ?? 0) : 0
  return <><h1>任务详情</h1><RunControls controller={controller} />
    {controller.operations.read.busy && !controller.run && <p>读取任务…</p>}
    {research ? <ResearchDecisionTrail key={research.run_id} run={research} sequence={sequence} verified={controller.runVerified}/>
      : <RunResultPanel controller={controller} />}
    <OcrPublicationLink controller={controller} />
    {research ? <details className="panel tech-details"><summary>技术日志</summary>
      <RunResultPanel controller={controller}/><RunFacts controller={controller} full/>
    </details> : <RunFacts controller={controller} full />}
    <DeliveryRunResults controller={controller} />
    <CitationRunResults controller={controller} />
  </>
}
