import type { RunEvent } from '../../api/events'
import type { ResearchDecision } from '../../api/researchDecisions'
import type { RunDetail, RunStepSummary } from '../../api/runs'

export interface ReaderResearchStep {
  key: string
  stepId: string
  attempt: number | null
  title: string
  status: string
  statusLabel: string
  evidenceIds: string[]
  evidenceCount: number
  decisions: ResearchDecision[]
}

interface TrailInput {
  runId: string
  run?: RunDetail | null
  status?: RunDetail['status']
  steps?: readonly RunStepSummary[]
  events?: readonly RunEvent[]
  /** Items from this run's research-decisions endpoint. */
  decisions?: readonly ResearchDecision[]
}

export interface ReaderResearchTrail {
  status: RunDetail['status'] | undefined
  summary: string
  steps: ReaderResearchStep[]
  evidenceIds: string[]
  completedFollowUps: number
  limitCount: number
}

const skillLabels: Record<string, string> = {
  'paper.grounded_qa': '核对论文原文',
  'paper.deep_read': '精读论文',
  'paper.screen': '初筛论文',
  'paper.citation_chain': '查阅引用链',
}
const stepLabels: Record<string, string> = {
  planned: '待执行', running: '进行中', succeeded: '已完成', partial: '部分完成',
  failed: '失败', cancelled: '已取消', stopped: '已停止', waiting_input: '等待补充',
  unrecorded: '未记录执行状态',
}
const endStates = new Set(['succeeded', 'partial', 'failed', 'cancelled'])
const decisionKinds = new Set(['follow_up', 'finding', 'conclusion', 'limitation'])
const uniqueStrings = (values: unknown): string[] => Array.isArray(values)
  ? [...new Set(values.filter((v): v is string => typeof v === 'string' && v.trim() !== ''))] : []
const attemptNumber = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null
const persistedStatus = (value: unknown) => value === 'ok' ? 'succeeded' : value === 'error' ? 'failed' : typeof value === 'string' ? value : undefined

function decisionFrom(payload: Record<string, unknown>): ResearchDecision | undefined {
  if (typeof payload.kind !== 'string' || !decisionKinds.has(payload.kind)
    || typeof payload.decision_id !== 'string' || typeof payload.step_id !== 'string'
    || typeof payload.summary !== 'string') return
  return {kind: payload.kind as ResearchDecision['kind'], decision_id: payload.decision_id,
    step_id: payload.step_id, summary: payload.summary, evidence_ids: uniqueStrings(payload.evidence_ids)}
}

interface StepGroup {
  id: string
  skill: string
  planned: boolean
  followUp: boolean
  attempts: Map<number | null, ReaderResearchStep>
}

function attemptRecord(group: StepGroup, attempt: number | null): ReaderResearchStep {
  const existing = group.attempts.get(attempt)
  if (existing) return existing
  const step: ReaderResearchStep = {
    key: JSON.stringify([group.id, attempt]), stepId: group.id, attempt, title: '',
    status: group.planned ? 'planned' : 'unrecorded', statusLabel: '',
    evidenceIds: [], evidenceCount: 0, decisions: [],
  }
  group.attempts.set(attempt, step)
  return step
}

function attemptNumbers(group: StepGroup): number[] {
  return [...group.attempts.keys()].filter((n): n is number => n !== null).sort((a, b) => a - b)
}

function addEvidence(step: ReaderResearchStep, ids: unknown, count?: unknown) {
  step.evidenceIds = uniqueStrings([...step.evidenceIds, ...uniqueStrings(ids)])
  step.evidenceCount = Math.max(step.evidenceCount, step.evidenceIds.length,
    typeof count === 'number' && Number.isSafeInteger(count) ? count : 0)
}

function runStatusAfter(event: RunEvent): RunDetail['status'] | undefined {
  switch (event.event_type) {
    case 'run.queued': return 'queued'
    case 'step.started':
    case 'run.started': return 'running'
    case 'run.waiting_input': return 'waiting_input'
    case 'run.failed': return 'failed'
    case 'run.cancelled': return 'cancelled'
    case 'run.finished':
      if (event.payload.status === 'succeeded' || event.payload.status === 'partial') return event.payload.status
  }
}

function summarize(trail: Omit<ReaderResearchTrail, 'summary'>, phase: string, cancelling: boolean) {
  const {status, steps, completedFollowUps, limitCount} = trail
  if (endStates.has(status ?? '')) {
    const parts = []
    if (status === 'failed') parts.push('研究失败')
    if (status === 'cancelled') parts.push('研究已取消')
    if (status === 'partial') parts.push('研究部分完成')
    const cited = uniqueStrings(steps.flatMap(step => step.decisions.flatMap(d => d.evidence_ids)))
    if (cited.length) parts.push('已关联 ' + cited.length + ' 处原文证据')
    if (completedFollowUps) parts.push('完成 ' + completedFollowUps + ' 次补查')
    if (limitCount) parts.push('有 ' + limitCount + ' 条证据局限')
    return parts.join('，') || '研究已完成'
  }
  if (cancelling) return '正在取消研究'
  if (status === 'waiting_input') return '等待补充信息'
  if (status === 'queued') return '研究已排队'
  const next = steps.find(step => step.status === 'running') ?? steps.find(step => step.status === 'planned')
  if (next) {
    const checking = steps.find(step => step.stepId === next.stepId && step.decisions.some(d => d.kind === 'follow_up'))
    const reason = checking?.decisions.find(d => d.kind === 'follow_up')?.summary.replace(/^回到原文补查[：:]\s*/, '')
    if (reason) return (next.status === 'running' ? '正在补查：' : '待补查：') + reason
    return next.status === 'running' ? '正在' + next.title : '正在准备查阅：' + next.title
  }
  if (phase) return phase
  if (status === 'running') return steps.length ? '研究进行中' : '正在准备查阅'
  return '正在读取研究记录'
}

export function buildReaderResearchTrail(input: TrailInput): ReaderResearchTrail {
  const {runId} = input
  const run = input.run?.run_id === runId ? input.run : undefined
  const rows = (input.steps ?? []).filter(row => row.run_id === runId).sort((a,b) => a.seq - b.seq)
  const events = (input.events ?? []).filter(event => event.run_id === runId).sort((a,b) => a.seq - b.seq)
  const groups = new Map<string, StepGroup>()
  const groupFor = (id: string) => {
    let group = groups.get(id)
    if (!group) {
      group = {id, skill: '', planned: false, followUp: false, attempts: new Map()}
      groups.set(id, group)
    }
    return group
  }
  for (const step of run?.plan?.steps ?? []) {
    const group = groupFor(step.step_id)
    group.planned = true
    group.skill = step.skill_id
  }
  for (const {event_type, payload} of events) {
    if (event_type === 'plan.ready' && payload.valid === true && payload.step_id !== 'evidence_review') {
      for (const id of uniqueStrings(payload.steps)) groupFor(id).planned = true
    }
  }
  const rowById = new Map(rows.map(row => [row.id, row]))
  for (const row of rows) {
    const group = groupFor(row.step_id)
    group.skill = row.skill_id
    const step = attemptRecord(group, row.attempt)
    step.status = persistedStatus(row.status) ?? 'unrecorded'
    addEvidence(step, [], row.evidence_count)
  }
  for (const {event_type, payload} of events) {
    if (event_type === 'plan.ready' && payload.valid === true && payload.step_id === 'evidence_review') {
      for (const id of uniqueStrings(payload.steps)) {
        const group = groupFor(id)
        group.planned = true
        group.followUp = true
      }
    }
  }
  // Start events are the only ordinary tool events carrying the attempt number.
  // Index the attempts first so a follow-up proposal can attach to its eventual execution.
  const firstStart = new Map<ReaderResearchStep, number>()
  for (const {event_type, payload, seq} of events) {
    const attempt = attemptNumber(payload.attempt)
    if (event_type === 'step.started' && typeof payload.step_id === 'string' && attempt !== null) {
      const step = attemptRecord(groupFor(payload.step_id), attempt)
      if (!firstStart.has(step)) firstStart.set(step, seq)
    }
  }
  for (const [id, output] of Object.entries(run?.output_steps ?? {})) {
    const group = groupFor(id)
    const numbers = attemptNumbers(group)
    const referenced = output.result_ref ? rowById.get(output.result_ref) : undefined
    const attempt = referenced?.step_id === id ? referenced.attempt : numbers.length === 1 ? numbers[0] : null
    const step = attemptRecord(group, attempt)
    if (!endStates.has(step.status)) step.status = persistedStatus(output.status) ?? step.status
    addEvidence(step, output.evidence_ids)
  }

  const observed = new Map<string, {attempt: number; seq: number}>()
  const snapshotSeq = run?.last_event_seq ?? 0
  function eventAttempt(event: RunEvent, id: string) {
    const explicit = attemptNumber(event.payload.attempt)
    if (explicit !== null) return explicit
    const ref = event.payload.result_ref
    const referenced = typeof ref === 'string' ? rowById.get(ref) : undefined
    if (referenced?.step_id === id) return referenced.attempt
    const start = observed.get(id)
    if (start && (start.seq > snapshotSeq || event.seq <= snapshotSeq)) return start.attempt
    const candidates = rows.filter(row => {
      if (row.step_id !== id) return false
      const step = groups.get(id)?.attempts.get(row.attempt)
      return step && (firstStart.get(step) ?? 0) <= event.seq
        && !(row.started_at && Date.parse(row.started_at) > Date.parse(event.timestamp))
    })
    // After a refresh the new stream starts at the detail watermark. A start from
    // before that watermark may describe an earlier attempt of the same step.
    if (event.seq > snapshotSeq && run) {
      const current = candidates.filter(row => row.status === 'running')
      if (current.length === 1) return current[0].attempt
    }
    if (candidates.length === 1) return candidates[0].attempt
    return null
  }
  const decisions = new Set<string>()
  const recordDecision = (item: ResearchDecision, active?: number | null) => {
    if (decisions.has(item.decision_id)) return
    decisions.add(item.decision_id)
    const group = groupFor(item.step_id)
    const numbers = attemptNumbers(group)
    group.followUp ||= item.kind === 'follow_up'
    group.planned ||= group.followUp
    const completed = [...group.attempts.values()].filter(step => ['succeeded','partial'].includes(step.status))
    const receipt = completed.length === 1 ? completed[0].attempt : null
    // A streamed decision with no identifiable receipt stays at step scope. The
    // historical endpoint has no event position, but its observation uses a saved result.
    const saved = receipt ?? (numbers.length === 1 ? numbers[0] : null)
    const attempt = item.kind === 'follow_up' ? numbers[0] : active === undefined ? saved : active
    const step = attemptRecord(group, attempt ?? null)
    const ids = uniqueStrings(item.evidence_ids)
    step.decisions.push({...item, evidence_ids: ids})
    addEvidence(step, ids)
  }
  let status = run?.status ?? input.status
  let cancelling = !!run?.cancel_requested
  let phase = ''
  let lastSeq = -1
  for (const event of events) {
    if (event.seq === lastSeq) continue
    lastSeq = event.seq
    const {event_type: type, payload} = event
    if (event.seq > (run?.last_event_seq ?? 0) && !endStates.has(status ?? '')) {
      status = runStatusAfter(event) ?? status
      cancelling ||= type === 'run.cancel_requested'
    }
    const id = payload.step_id
    if (type === 'research.decision') {
      const decision = decisionFrom(payload)
      if (decision) recordDecision(decision, eventAttempt(event, decision.step_id))
      continue
    }
    if (type === 'plan.ready') {
      phase = payload.valid === true ? '已生成研究计划' : '研究计划正在校验'
      continue
    }
    if (typeof id !== 'string') continue
    if (type === 'step.started' && !payload.skill_id && !attemptNumber(payload.attempt) && (id === 'plan' || id === 'classify')) {
      phase = id === 'plan' ? '正在制定研究计划' : '正在分析问题'
      continue
    }
    if (!['step.started','step.failed','tool.finished','evidence.added'].includes(type)) continue
    phase = ''
    const group = groupFor(id)
    if (typeof payload.skill_id === 'string') group.skill = payload.skill_id
    const explicit = attemptNumber(payload.attempt)
    if (type === 'step.started' && explicit !== null) observed.set(id, {attempt: explicit, seq:event.seq})
    const step = attemptRecord(group, eventAttempt(event, id))
    if (!endStates.has(step.status)) {
      if (type === 'step.started') step.status = 'running'
      if (type === 'step.failed') step.status = 'failed'
      if (type === 'tool.finished') step.status = persistedStatus(payload.status) ?? step.status
    }
    if (type === 'tool.finished' || type === 'evidence.added') addEvidence(step, payload.evidence_ids, payload.count)
  }
  for (const item of input.decisions ?? []) recordDecision(item)

  const steps: ReaderResearchStep[] = []
  let completedFollowUps = 0
  let stepNumber = 0
  for (const group of groups.values()) {
    stepNumber++
    if (!group.attempts.size) attemptRecord(group, null)
    if (group.followUp && [...group.attempts.values()].some(step => ['succeeded','partial'].includes(step.status))) completedFollowUps++
    const latestAttempt = attemptNumbers(group).at(-1)
    for (const step of [...group.attempts.values()].sort((a,b) => (a.attempt ?? 0) - (b.attempt ?? 0))) {
      const fallback = /[\u4e00-\u9fff]/.test(group.id) ? group.id : '查阅步骤 ' + stepNumber
      step.title = group.followUp ? '补查原文' : skillLabels[group.skill] ?? fallback
      if (step.status === 'running') {
        const superseded = step.attempt !== null && latestAttempt !== undefined && step.attempt < latestAttempt
        if (superseded || status === 'failed' || status === 'cancelled') step.status = 'stopped'
        else if (endStates.has(status ?? '')) step.status = 'unrecorded'
        else if (status === 'waiting_input' && run?.pending_input?.step_id === group.id
          && run.pending_input.attempt === step.attempt) step.status = 'waiting_input'
      } else if (step.status === 'planned' && endStates.has(status ?? '')) step.status = 'unrecorded'
      step.statusLabel = stepLabels[step.status] ?? '未记录执行状态'
      steps.push(step)
    }
  }
  const limitCount = new Set(steps.flatMap(step => step.decisions.filter(d => d.kind === 'limitation').map(d => d.summary))).size
  const evidenceIds = uniqueStrings(steps.flatMap(step => step.evidenceIds))
  const trail = {status, steps, evidenceIds, completedFollowUps, limitCount}
  return {...trail, summary: summarize(trail, phase, cancelling)}
}
