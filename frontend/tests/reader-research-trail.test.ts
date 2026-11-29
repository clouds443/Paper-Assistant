import { describe, expect, it } from 'vitest'
import type { RunDetail, RunStepSummary } from '../src/api/runs'
import type { RunEvent } from '../src/api/events'
import type { ResearchDecision } from '../src/api/researchDecisions'
import { buildReaderResearchTrail } from '../src/features/reader/readerResearchTrail'

const runId = 'r1'
const run = (overrides: Partial<RunDetail> = {}): RunDetail => ({
  run_id: runId, project_id: 'p', operation: 'agent.run', task_type: 'research.question',
  status: 'running', cancel_requested: false, created_at: '', updated_at: '', last_event_seq: 3,
  usage_scope: 'unavailable', usage_source: 'unavailable', ...overrides,
})
const row = (step_id: string, attempt: number, status: string, extras: Partial<RunStepSummary> = {}): RunStepSummary => ({
  step_id, status, attempt, run_id: runId, id: step_id + attempt, skill_id: 'paper.grounded_qa',
  seq: attempt, usage_scope: 'unavailable', usage_source: 'unavailable', evidence_count: 0, ...extras,
})
const event = (seq: number, event_type: string, payload: Record<string, unknown>): RunEvent => ({
  seq, event_type, payload, run_id: runId, schema_version: '1', timestamp: '',
})
const follow: ResearchDecision = { decision_id: 'follow-up', step_id: 'verify', kind: 'follow_up',
  summary: '回到原文补查：测试规模未说明。', evidence_ids: [] }
const finding: ResearchDecision = { decision_id: 'verify:finding:0', step_id: 'verify', kind: 'finding',
  summary: '表三列出 42 个样本。', evidence_ids: ['e1', 'e1'] }

describe('reader research trail', () => {
  it('uses only accepted plan ids and current execution facts', () => {
    const value = buildReaderResearchTrail({runId, run: run({status: 'queued'}), events: [
      event(4, 'run.started', {}), event(5, 'step.started', {step_id: 'classify'}),
      event(6, 'step.started', {step_id: 'plan'}),
      event(7, 'plan.ready', {valid: false, steps: ['discarded']}),
      event(8, 'plan.ready', {valid: true, steps: ['read', 'check']}),
      event(9, 'step.started', {step_id: 'read', skill_id: 'paper.deep_read', attempt: 1}),
    ]})
    expect(value.status).toBe('running')
    expect(value.steps.map(s => [s.stepId, s.status])).toEqual([['read', 'running'], ['check', 'planned']])
    expect(value.steps[0].title).toContain('精读')
    expect(value.summary).toContain(value.steps[0].title)
  })

  it('binds unnumbered completion and counted evidence to the observed attempt and deduplicates replay', () => {
    const finished = event(12, 'tool.finished', {step_id: 'read', status: 'partial', evidence_ids: ['e1','e1']})
    const value = buildReaderResearchTrail({runId, run: run(), steps: [row('read',1,'failed'), row('read',2,'running')],
      events: [event(11,'step.started',{step_id: 'read', attempt: 2}), finished, finished,
        event(13, 'evidence.added', {step_id:'read', count: 3})]})
    expect(value.steps.map(s => [s.attempt,s.status,s.evidenceCount,s.evidenceIds])).toEqual([
      [1,'failed',0,[]], [2,'partial',3,['e1']],
    ])
    expect(value.evidenceIds).toEqual(['e1'])
  })

  it('keeps the saved final state when replaying stale starts, and ignores another run', () => {
    const value = buildReaderResearchTrail({runId, run: run({status:'succeeded',last_event_seq: 22}),
      steps:[row('read',1,'succeeded'),row('unrelated',1,'running',{run_id:'other'})], events:[
        event(10,'run.started',{}),event(12,'step.started',{step_id:'read',attempt:1}),
        {...event(25,'run.failed',{}),run_id:'other'},
      ]})
    expect(value.status).toBe('succeeded')
    expect(value.steps.map(s => [s.stepId,s.status])).toEqual([['read','succeeded']])
  })

  it('combines the follow-up decision, accepted extension, step receipt and source ids once', () => {
    const value = buildReaderResearchTrail({runId, run: run({last_event_seq: 20, status:'succeeded',
      plan:{goal:'研究', steps:[{step_id:'verify',skill_id:'paper.grounded_qa'}]},
      output_steps:{verify:{status:'ok',result_ref:'verify2',evidence_ids:['e1','e2']}}}),
      steps:[row('verify',1,'failed'),row('verify',2,'succeeded',{evidence_count:2})],
      events:[event(5,'plan.ready',{valid:true,step_id:'evidence_review',steps:['verify'],
        extension:{steps:[{id:'verify',skill_id:'paper.grounded_qa'}]}}),
        event(6,'research.decision',follow),event(7,'step.started',{step_id:'verify',attempt:1}),
        event(9,'step.started',{step_id:'verify',attempt:2}), event(16,'research.decision',finding)],
      decisions:[follow, finding]})
    expect(value.steps).toHaveLength(2)
    expect(value.steps[0].decisions.map(d=>d.kind)).toEqual(['follow_up'])
    expect(value.steps[1].decisions).toEqual([{...finding,evidence_ids:['e1']}])
    expect(value.steps[1].evidenceIds).toEqual(['e1','e2'])
    expect(value.steps[1].title).toContain('补查')
    // e2 was retrieved but never attached to a research finding or conclusion.
    expect(value.summary).toBe('已关联 1 处原文证据，完成 1 次补查')
    expect(value.completedFollowUps).toBe(1)
  })

  it.each(['failed', 'cancelled'] as const)('stops presenting a stale attempt as active after run.%s', status => {
    const value = buildReaderResearchTrail({runId, run:run(), steps:[row('read',1,'running')],
      events:[event(15,'run.' + status,{})]})
    expect(value.status).toBe(status)
    expect(value.steps[0].statusLabel).toBe('已停止')
    expect(value.summary).toContain(status === 'failed' ? '失败' : '取消')
  })

  it('keeps an old run with only a recorded limitation readable without manufacturing an attempt', () => {
    const value = buildReaderResearchTrail({runId, status:'partial', decisions:[
      {decision_id:'final',kind:'limitation',step_id:'read',summary:'仍缺样本量。',evidence_ids:[]},
    ]})
    expect(value.steps).toHaveLength(1)
    expect(value.steps[0]).toMatchObject({attempt:null, status:'unrecorded', decisions:[{summary:'仍缺样本量。'}]})
    expect(value.summary).toContain('1 条证据局限')
    expect(buildReaderResearchTrail({runId,run: run({run_id:'other'})}).steps).toEqual([])
  })

  it('distinguishes a research plan, a proposed follow-up, and its live execution and reason', () => {
    const base = {runId, run:run()}
    expect(buildReaderResearchTrail(base).summary).toContain('正在准备查阅')
    const pending = buildReaderResearchTrail({...base, decisions:[follow]})
    expect(pending.summary).toBe('待补查：测试规模未说明。')
    expect(pending.completedFollowUps).toBe(0)
    const executing = buildReaderResearchTrail({...base, decisions:[follow],steps:[row('verify',1,'running')]})
    expect(executing.summary).toBe('正在补查：测试规模未说明。')
    expect(executing.completedFollowUps).toBe(0)
    const failed = buildReaderResearchTrail({...base, decisions:[follow],steps:[row('verify',1,'failed')],status:'failed',
      run: run({status:'failed'})})
    expect(failed.completedFollowUps).toBe(0)
  })

  it('reports completed partial follow-up receipts once while preserving the unresolved limitation', () => {
    const value = buildReaderResearchTrail({runId, run:run({status:'partial'}),
      steps:[row('verify',1,'partial')], decisions:[follow,{...finding,kind:'limitation',summary:'仍缺对照组。'}]})
    expect(value.completedFollowUps).toBe(1)
    expect(value.limitCount).toBe(1)
    expect(value.summary).toContain('部分完成')
    expect(value.summary).toContain('1 条证据局限')
  })

  it('retains snapshot execution order when only the extension plan is streamed', () => {
    const value = buildReaderResearchTrail({runId,run:run(),steps:[row('read',1,'partial')],
      events:[event(7,'plan.ready',{valid:true,step_id:'evidence_review',steps:['verify']})],decisions:[follow]})
    expect(value.steps.map(s => s.stepId)).toEqual(['read','verify'])
  })

  it('never credits a future retry with an earlier event whose attempt is unknown', () => {
    const value = buildReaderResearchTrail({runId, run:run(), events:[
      event(4,'tool.finished',{step_id:'read',status:'partial',evidence_ids:['first']}),
      event(5,'step.started',{step_id:'read',attempt:2}),
    ]})
    expect(value.steps.map(s => [s.attempt,s.status,s.evidenceIds])).toEqual([
      [null,'partial',['first']],[2,'running',[]],
    ])
  })

  it('uses a refreshed attempt after a sequence gap rather than a start retained from the old stream', () => {
    const value = buildReaderResearchTrail({runId,run:run({last_event_seq:15}), steps:[row('read',1,'failed'),row('read',2,'running')],
      events:[event(6,'step.started',{step_id:'read',attempt:1}),event(16,'tool.finished',{step_id:'read',status:'ok',evidence_ids:['new']})]})
    expect(value.steps.map(s => [s.attempt,s.status,s.evidenceIds])).toEqual([
      [1,'failed',[]],[2,'succeeded',['new']],
    ])
  })

  it('shows the only live retry even if the previous start lost its finish event', () => {
    const value = buildReaderResearchTrail({runId, run:run({status:'queued'}),
      events:[event(6,'step.started',{step_id:'read',attempt:1}),event(8,'step.started',{step_id:'read',attempt:2})]})
    expect(value.status).toBe('running')
    expect(value.steps.map(s => s.status)).toEqual(['stopped','running'])
  })

  it('keeps a decision without an attempt on the logical step if a later retry is the only known receipt', () => {
    const value = buildReaderResearchTrail({runId,run:run(), events:[
      event(4,'research.decision',finding),event(7,'step.started',{step_id:'verify',attempt:2}),
    ]})
    expect(value.steps.map(s => [s.attempt,s.evidenceIds])).toEqual([[null,['e1']],[2,[]]])
  })
})
