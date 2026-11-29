import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import { subscribeRun, type RunEvent } from '../../api/events'
import { getRunSnapshot } from '../../api/runSnapshot'
import { agentCreateAdapter, cancelRun, getRunStep, postCreate, resumeRun,
  type CapturedCreate, type CreateAdapter, type CreateBody, type PendingResume,
  type RunDetail, type RunStepDetail, type RunStepSummary } from '../../api/runs'

const PREFIX = 'paper-assistant:runs:v1:'
const key = (scope: 'project' | 'run', id: string, operation: string) => `${PREFIX}${scope}:${encodeURIComponent(id)}:${operation}`
const terminal = new Set(['succeeded', 'partial', 'failed', 'cancelled'])
type Operation = { busy: boolean; error: unknown }
type OperationName = 'create' | 'resume' | 'cancel' | 'read' | 'sse' | 'attempt'
/** Acknowledgement of one captured POST, distinct from active-run rehydration. */
export type ConfirmedCreateReceipt = { projectId: string; idempotencyKey: string; runId: string }
const idle = (): Record<OperationName, Operation> => Object.fromEntries(
  ['create', 'resume', 'cancel', 'read', 'sse', 'attempt'].map(name => [name, { busy: false, error: null }]),
) as Record<OperationName, Operation>
const copy = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T
const object = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
function load<T>(storageKey: string, valid: (value: unknown) => value is T): T | null {
  const raw = sessionStorage.getItem(storageKey)
  if (raw === null) return null
  const value: unknown = JSON.parse(raw)
  if (!valid(value)) throw new Error('待确认操作记录无效；请检查后明确开始新任务。')
  return value
}
const validCreate = (value: unknown): value is CapturedCreate => object(value) && typeof value.projectId === 'string'
  && typeof value.idempotencyKey === 'string' && !!value.idempotencyKey && typeof value.adapterId === 'string'
  && typeof value.route === 'string' && value.route.startsWith(`/api/v1/projects/${encodeURIComponent(value.projectId)}/`)
  && object(value.body) && typeof value.body.task_type === 'string' && typeof value.body.message === 'string'
  && Array.isArray(value.body.paper_ids) && value.body.paper_ids.every(id => typeof id === 'string')
  && Array.isArray(value.body.dataset_ids) && value.body.dataset_ids.every(id => typeof id === 'string')
  && object(value.body.options) && 'requestBody' in value
const validResume = (value: unknown): value is PendingResume => object(value) && typeof value.runId === 'string'
  && typeof value.interruptId === 'string' && !!value.interruptId && typeof value.resumeNonce === 'string'
  && !!value.resumeNonce && object(value.answer)

/** Shared mutation/read/SSE lifecycle. Effects perform GET and SSE only. */
export function useRunController({ projectId, runId: routeRunId, createAdapter = agentCreateAdapter, rehydrate = true, createSlot, isolatedActive = false, onCreateConfirmed }: {
  projectId?: string; runId?: string; createAdapter?: CreateAdapter; rehydrate?: boolean; createSlot?: string
  isolatedActive?: boolean
  onCreateConfirmed?: (receipt: ConfirmedCreateReceipt, operation: CapturedCreate) => void
}) {
  const createOperation = createSlot ? `create:${encodeURIComponent(createSlot)}` : 'create'
  const activeOperation = isolatedActive && createSlot ? `active:${encodeURIComponent(createSlot)}` : 'active'
  const [localRun, setLocalRun] = useState<{ projectId?: string; id?: string }>({ projectId })
  const runId = routeRunId ?? (localRun.projectId === projectId ? localRun.id : undefined)
  const baseScope = JSON.stringify([projectId, runId, createOperation])
  const scopeGeneration = useRef({ base: baseScope, generation: 0 })
  if (scopeGeneration.current.base !== baseScope) scopeGeneration.current = { base: baseScope, generation: scopeGeneration.current.generation + 1 }
  const scope = `${baseScope}:${scopeGeneration.current.generation}`
  const scopeRef = useRef(scope); scopeRef.current = scope
  const alive = useRef(true)
  const [run, setRun] = useState<RunDetail | null>(null)
  const [steps, setSteps] = useState<RunStepSummary[]>([])
  const [events, setEvents] = useState<RunEvent[]>([])
  const [attempt, setAttempt] = useState<RunStepDetail | null>(null)
  const [pendingCreate, setPendingCreate] = useState<CapturedCreate | null>(null)
  const [createReceipt, setCreateReceipt] = useState<ConfirmedCreateReceipt | null>(null)
  const [pendingResume, setPendingResume] = useState<PendingResume | null>(null)
  const [resumeStorageBlocked, setResumeStorageBlocked] = useState(false)
  const [storageError, setStorageError] = useState<unknown>(null)
  const [operations, setOperations] = useState(idle)
  const readEpoch = useRef(0), sseEpoch = useRef(0), attemptEpoch = useRef(0), cursor = useRef(0)
  const readAbort = useRef<AbortController | null>(null), streamAbort = useRef<AbortController | null>(null)
  const attemptAbort = useRef<AbortController | null>(null)
  const mutationAbort = useRef(new Set<AbortController>())
  const locks = useRef(new Set<OperationName>())
  const verifiedRun = useRef<{ scope: string; runId: string; projectId: string } | null>(null)
  const patch = useCallback((name: OperationName, value: Partial<Operation>) => {
    if (alive.current) setOperations(current => ({ ...current, [name]: { ...current[name], ...value } }))
  }, [])
  const matches = (captured: string) => alive.current && scopeRef.current === captured
  const isVerifiedRun = () => matches(scope) && verifiedRun.current?.scope === scope
    && verifiedRun.current.runId === runId && (!projectId || verifiedRun.current.projectId === projectId)
  const refreshRef = useRef<() => Promise<void>>(async () => {})

  const refresh = useCallback(async () => {
    if (!runId) return
    verifiedRun.current = null
    const captured = scope, epoch = ++readEpoch.current
    readAbort.current?.abort(); streamAbort.current?.abort(); ++sseEpoch.current
    const controller = new AbortController(); readAbort.current = controller
    patch('read', { busy: true, error: null }); patch('sse', { busy: false, error: null })
    try {
      const { run: detail, steps: rows } = await getRunSnapshot(runId, projectId, controller.signal)
      if (!matches(captured) || epoch !== readEpoch.current) return
      verifiedRun.current = { scope: captured, runId, projectId: detail.project_id }
      setRun(detail); setSteps(rows)
      cursor.current = Math.max(cursor.current, detail.last_event_seq ?? 0)
      if (terminal.has(detail.status)) return
      const streamController = new AbortController(); streamAbort.current = streamController
      const subscriptionEpoch = ++sseEpoch.current
      const valid = () => matches(captured) && subscriptionEpoch === sseEpoch.current && !streamController.signal.aborted
      patch('sse', { busy: true, error: null })
      void subscribeRun(runId, cursor.current, {
        signal: streamController.signal,
        onEvent: event => {
          if (!valid() || event.run_id !== runId || event.seq <= cursor.current) return
          if (event.seq !== cursor.current + 1) { void refreshRef.current(); return }
          cursor.current = event.seq; setEvents(previous => [...previous, event])
          const acceptedPlan = event.event_type === 'plan.ready' && event.payload.valid === true
          const startedSkill = event.event_type === 'step.started' && typeof event.payload.skill_id === 'string'
          const researchProgress = detail.task_type === 'research.question' && (acceptedPlan || startedSkill)
          if (researchProgress || ['run.waiting_input', 'run.finished', 'run.failed', 'run.cancelled',
            'run.cancel_requested', 'tool.finished', 'step.failed'].includes(event.event_type)) void refreshRef.current()
        },
        onGap: () => { if (valid()) patch('sse', { busy: true }) },
        onError: error => { if (valid()) patch('sse', { busy: false, error }) },
        onEnded: () => { if (valid()) { patch('sse', { busy: false }); void refreshRef.current() } },
        onParked: () => { if (valid()) { patch('sse', { busy: false }); void refreshRef.current() } },
      })
    } catch (error) {
      if (matches(captured) && epoch === readEpoch.current && !controller.signal.aborted) patch('read', { error })
    } finally {
      if (matches(captured) && epoch === readEpoch.current) patch('read', { busy: false })
    }
  }, [scope, runId, projectId, patch])
  refreshRef.current = refresh
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false; readAbort.current?.abort(); streamAbort.current?.abort(); attemptAbort.current?.abort(); mutationAbort.current.forEach(controller => controller.abort()) }
  }, [])
  useEffect(() => {
    setPendingCreate(null); setCreateReceipt(null); setStorageError(null)
    if (!projectId) return
    try {
      const saved = load(key('project', projectId, createOperation), validCreate)
      if (saved && saved.projectId !== projectId) throw new Error('待确认创建操作的项目不匹配')
      setPendingCreate(saved)
      if (!routeRunId && rehydrate) setLocalRun({ projectId, id: sessionStorage.getItem(key('project', projectId, activeOperation)) ?? undefined })
    } catch (error) { setStorageError(error) }
  }, [projectId, routeRunId, rehydrate, createOperation, activeOperation])
  useEffect(() => {
    readAbort.current?.abort(); streamAbort.current?.abort(); attemptAbort.current?.abort()
    mutationAbort.current.forEach(controller => controller.abort()); locks.current.clear()
    ++readEpoch.current; ++sseEpoch.current; ++attemptEpoch.current; cursor.current = 0
    verifiedRun.current = null
    setRun(null); setSteps([]); setEvents([]); setAttempt(null); setOperations(idle()); setPendingResume(null); setResumeStorageBlocked(false)
    if (runId) {
      try {
        const saved = load(key('run', runId, 'resume'), validResume)
        if (saved && saved.runId !== runId) throw new Error('待确认恢复操作的任务不匹配')
        setPendingResume(saved)
      } catch (error) { setStorageError(error); setResumeStorageBlocked(true) }
      void refreshRef.current()
    }
    return () => { readAbort.current?.abort(); streamAbort.current?.abort(); attemptAbort.current?.abort() }
  }, [scope, runId])
  const sendCreate = async (operation: CapturedCreate) => {
    if (locks.current.has('create')) return
    const captured = scope, controller = new AbortController()
    setCreateReceipt(null)
    locks.current.add('create'); mutationAbort.current.add(controller); patch('create', { busy: true, error: null })
    try {
      if (operation.projectId !== projectId || operation.adapterId !== createAdapter.id
        || operation.route !== createAdapter.route(operation.projectId)) throw new Error('原创建操作需要匹配的创建入口；请保留原记录。')
      const result = await postCreate(operation, controller.signal)
      if (!matches(captured)) return
      if (result.project_id !== operation.projectId || typeof result.run_id !== 'string' || !result.run_id) throw new Error('创建收据的任务或项目不匹配')
      const receipt = { projectId: operation.projectId, idempotencyKey: operation.idempotencyKey, runId: result.run_id }
      // Save the reader's turn before releasing the key. A lost local write can
      // then replay the same accepted POST instead of starting a second task.
      onCreateConfirmed?.(receipt, operation)
      sessionStorage.setItem(key('project', operation.projectId, activeOperation), result.run_id)
      sessionStorage.removeItem(key('project', operation.projectId, createOperation)); setPendingCreate(null)
      setCreateReceipt(receipt)
      setLocalRun({ projectId, id: result.run_id })
    } catch (error) { if (matches(captured)) patch('create', { error }) }
    finally { mutationAbort.current.delete(controller); if (matches(captured)) { locks.current.delete('create'); patch('create', { busy: false }) } }
  }
  const create = async (body: CreateBody) => {
    if (!projectId || pendingCreate || storageError || locks.current.has('create')) return
    try {
      const operation = copy({ projectId, idempotencyKey: crypto.randomUUID(), body,
        adapterId: createAdapter.id, route: createAdapter.route(projectId), requestBody: createAdapter.body(body) })
      sessionStorage.setItem(key('project', projectId, createOperation), JSON.stringify(operation)); setPendingCreate(operation)
      await sendCreate(operation)
    } catch (error) { setStorageError(error); patch('create', { error }) }
  }
  const sendResume = async (operation: PendingResume) => {
    if (!isVerifiedRun() || operation.runId !== runId || locks.current.has('resume')) return
    const captured = scope, controller = new AbortController()
    locks.current.add('resume'); mutationAbort.current.add(controller); patch('resume', { busy: true, error: null })
    try {
      const receipt = await resumeRun(operation, controller.signal)
      if (!matches(captured)) return
      if (receipt.run_id !== operation.runId || receipt.accepted_interrupt_id !== operation.interruptId
        || receipt.resume_nonce !== operation.resumeNonce) throw new Error('恢复收据身份不匹配；原操作仍待确认')
      sessionStorage.removeItem(key('run', operation.runId, 'resume')); setPendingResume(null)
      await refreshRef.current()
    } catch (error) {
      if (matches(captured)) {
        patch('resume', { error })
        if (error instanceof ApiError && error.status === 409) await refreshRef.current()
      }
    } finally { mutationAbort.current.delete(controller); if (matches(captured)) { locks.current.delete('resume'); patch('resume', { busy: false }) } }
  }
  const resume = async (answer: Record<string, unknown>) => {
    if (!isVerifiedRun() || !runId || !run?.pending_input || pendingResume || storageError || locks.current.has('resume')) return
    try {
      const operation = copy({ runId, interruptId: run.pending_input.interrupt_id, resumeNonce: crypto.randomUUID(), answer })
      sessionStorage.setItem(key('run', runId, 'resume'), JSON.stringify(operation)); setPendingResume(operation)
      await sendResume(operation)
    } catch (error) { setStorageError(error); patch('resume', { error }) }
  }
  const cancel = async () => {
    if (!isVerifiedRun() || !runId || locks.current.has('cancel')) return
    const captured = scope, controller = new AbortController()
    locks.current.add('cancel'); mutationAbort.current.add(controller); patch('cancel', { busy: true, error: null })
    try {
      const result = await cancelRun(runId, undefined, controller.signal)
      if (matches(captured)) {
        if (result.run_id !== runId || (projectId && result.project_id !== projectId)) throw new Error('取消收据身份不匹配')
        // A summary response may predate a newer terminal read. Re-read after
        // acceptance instead of merging it, also fencing any earlier GET epoch.
        await refreshRef.current()
      }
    } catch (error) { if (matches(captured)) patch('cancel', { error }) }
    finally { mutationAbort.current.delete(controller); if (matches(captured)) { locks.current.delete('cancel'); patch('cancel', { busy: false }) } }
  }
  const selectAttempt = async (stepId: string, number: number) => {
    if (!runId) return
    const captured = scope, epoch = ++attemptEpoch.current
    attemptAbort.current?.abort(); const controller = new AbortController(); attemptAbort.current = controller
    setAttempt(null); patch('attempt', { busy: true, error: null })
    try {
      const result = await getRunStep(runId, stepId, number, controller.signal)
      if (!matches(captured) || epoch !== attemptEpoch.current) return
      if (result.run_id !== runId || result.step_id !== stepId || result.attempt !== number) throw new Error('步骤 attempt 身份不匹配')
      setAttempt(result)
    } catch (error) { if (matches(captured) && epoch === attemptEpoch.current && !controller.signal.aborted) patch('attempt', { error }) }
    finally { if (matches(captured) && epoch === attemptEpoch.current) patch('attempt', { busy: false }) }
  }
  const newTask = () => {
    if (!projectId || locks.current.size) return
    try {
      sessionStorage.removeItem(key('project', projectId, createOperation)); sessionStorage.removeItem(key('project', projectId, activeOperation))
      setPendingCreate(null); setCreateReceipt(null); setStorageError(null); setLocalRun({ projectId }); patch('create', { error: null })
    } catch (error) { setStorageError(error) }
  }
  const discardResume = () => {
    if (!isVerifiedRun() || !runId || locks.current.has('resume')) return
    try {
      sessionStorage.removeItem(key('run', runId, 'resume'))
      setPendingResume(null); setResumeStorageBlocked(false); setStorageError(null); patch('resume', { error: null })
    } catch (error) { setStorageError(error) }
  }
  return { run, runVerified: isVerifiedRun(), createReceipt: createReceipt?.projectId === projectId ? createReceipt : null,
    steps, events, attempt, pendingCreate, pendingResume, resumeStorageBlocked, storageError, operations,
    create, retryCreate: () => pendingCreate ? sendCreate(pendingCreate) : Promise.resolve(),
    resume, retryResume: () => pendingResume ? sendResume(pendingResume) : Promise.resolve(),
    cancel, refresh, retrySse: refresh, selectAttempt, newTask, discardResume }
}
export type RunController = ReturnType<typeof useRunController>
