import { getRun, getRunSteps } from './runs'

export class RunIdentityError extends Error {}

/** A subsequent SSE subscription starts at the cursor in this detail.
 * Read rows after that cursor so a step committed during either GET cannot be skipped. */
export async function getRunSnapshot(runId: string, projectId: string | undefined, signal: AbortSignal) {
  const run = await getRun(runId, signal)
  if (run.run_id !== runId || (projectId && run.project_id !== projectId)) {
    throw new RunIdentityError('任务归属或步骤身份不匹配')
  }
  signal.throwIfAborted()
  const steps = await getRunSteps(runId, signal)
  if (!Array.isArray(steps) || steps.some(row => row.run_id !== runId)) {
    throw new RunIdentityError('任务归属或步骤身份不匹配')
  }
  return { run, steps }
}
