// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { getRun, getRunSteps, type RunDetail, type RunStepSummary } from '../src/api/runs'
import { useReaderTrailRecords } from '../src/features/reader/useReaderTrailRecords'

vi.mock('../src/api/runs', () => ({ getRun: vi.fn(), getRunSteps: vi.fn() }))
afterEach(() => { cleanup(); vi.resetAllMocks() })
const run: RunDetail = {
  run_id: 'r1', project_id: 'p1', task_type: 'research.question', operation: 'agent.run', status: 'succeeded',
  created_at: '', updated_at: '', last_event_seq: 10, cancel_requested: false, usage_source: 'unavailable', usage_scope: 'unavailable',
}
const step: RunStepSummary = {
  id: 'receipt', run_id: 'r1', step_id: 'read', skill_id: 'paper.grounded_qa', attempt: 1, seq: 1, status: 'succeeded',
  usage_source: 'unavailable', usage_scope: 'unavailable', evidence_count: 0,
}
const history = { projectId: 'p1', runId: 'r1', verified: true, active: false, open: false,
  currentRun: null as RunDetail | null, currentSteps: [] as RunStepSummary[] }

it('uses the current validated controller snapshot without a second reader', () => {
  const { result } = renderHook(() => useReaderTrailRecords({
    ...history, active: true, open: true, currentRun: run, currentSteps: [step],
  }))
  expect(result.current.run).toEqual(run)
  expect(result.current.steps).toEqual([step])
  expect(getRun).not.toHaveBeenCalled()
  expect(getRunSteps).not.toHaveBeenCalled()
})

it('loads historical receipts only on expansion and reuses them when reopened', async () => {
  vi.mocked(getRun).mockResolvedValue(run)
  vi.mocked(getRunSteps).mockResolvedValue([step])
  const hook = renderHook(useReaderTrailRecords, { initialProps: history })
  expect(getRun).not.toHaveBeenCalled()
  hook.rerender({ ...history, open: true })
  await waitFor(() => expect(hook.result.current.steps).toEqual([step]))
  hook.rerender(history)
  hook.rerender({ ...history, open: true })
  expect(hook.result.current.run).toEqual(run)
  expect(getRun).toHaveBeenCalledTimes(1)
})

it('drops a superseded read and allows an explicit retry of an identity mismatch', async () => {
  let resolveFirst!: (value: RunDetail) => void
  vi.mocked(getRun).mockReturnValueOnce(new Promise(resolve => { resolveFirst = resolve }))
    .mockResolvedValue({ ...run, run_id: 'r2' })
  vi.mocked(getRunSteps).mockResolvedValue([step])
  const hook = renderHook(useReaderTrailRecords, { initialProps: { ...history, open: true } })
  const signal = vi.mocked(getRun).mock.calls[0]![1]!
  hook.rerender({ ...history, open: true, runId: 'r2' })
  expect(signal.aborted).toBe(true)
  await act(async () => resolveFirst(run))
  await waitFor(() => expect(hook.result.current.error).toBeTruthy())
  expect(hook.result.current.run).toBeNull()
  vi.mocked(getRunSteps).mockResolvedValue([{ ...step, run_id: 'r2' }])
  act(() => hook.result.current.retry())
  await waitFor(() => expect(hook.result.current.steps[0]?.run_id).toBe('r2'))
  expect(hook.result.current.error).toBeNull()
})

it('recovers an expanded historical turn whose local terminal status was never saved', async () => {
  vi.mocked(getRun).mockResolvedValue(run)
  vi.mocked(getRunSteps).mockResolvedValue([step])
  const hook = renderHook(() => useReaderTrailRecords({ ...history, verified: false, open: true }))
  await waitFor(() => expect(hook.result.current.run?.status).toBe('succeeded'))
})
