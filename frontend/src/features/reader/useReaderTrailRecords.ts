import { useEffect, useState } from 'react'
import type { RunDetail, RunStepSummary } from '../../api/runs'
import { getRunSnapshot, RunIdentityError } from '../../api/runSnapshot'

type Inputs = {
  projectId: string; runId: string; active: boolean; open: boolean; verified: boolean
  currentRun: RunDetail | null; currentSteps: RunStepSummary[]
}
type Snapshot = { run: RunDetail; steps: RunStepSummary[] }
type Read = { key: string; snapshot: Snapshot | null; error: unknown }

export function useReaderTrailRecords({ projectId, runId, active, open, verified, currentRun, currentSteps }: Inputs) {
  const key = JSON.stringify([projectId, runId])
  const [read, setRead] = useState<Read | null>(null)
  const [attempt, setAttempt] = useState(0)
  const history = read?.key === key ? read : null
  const cached = !!history?.snapshot
  const shouldRead = !active && open && !cached

  useEffect(() => {
    if (!shouldRead) return
    const controller = new AbortController()
    setRead({ key, snapshot: null, error: null })
    void getRunSnapshot(runId, projectId, controller.signal).then(snapshot => {
      if (controller.signal.aborted) return
      if (snapshot.run.task_type !== 'research.question') throw new RunIdentityError('此任务与阅读对话不匹配')
      setRead({ key, snapshot, error: null })
    }).catch(error => {
      if (!controller.signal.aborted) setRead({ key, snapshot: null, error })
    })
    return () => controller.abort()
  }, [key, projectId, runId, shouldRead, attempt])

  const current = active && currentRun?.run_id === runId && currentRun.project_id === projectId
    && currentRun.task_type === 'research.question' ? currentRun : null
  const saved = active ? null : history
  return {
    run: current ?? saved?.snapshot?.run ?? null,
    steps: current ? currentSteps : saved?.snapshot?.steps ?? [],
    error: saved?.error ?? null,
    loading: active ? !verified : shouldRead && !saved?.error,
    retry: () => setAttempt(n => n + 1),
  }
}
