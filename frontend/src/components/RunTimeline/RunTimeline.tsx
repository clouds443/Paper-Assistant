import { useEffect, useRef, useState } from 'react'

import { TERMINAL_EVENTS, subscribeRun, type RunEvent } from '../../api/events'

const EVENT_LABELS: Record<string, string> = {
  'run.queued': '已入队',
  'run.started': '开始执行',
  'plan.ready': '计划已生成',
  'step.started': '步骤开始',
  'step.progress': '步骤进度',
  'step.failed': '步骤失败',
  'tool.finished': '工具完成',
  'evidence.added': '新增证据',
  'artifact.ready': '产物就绪',
  'run.waiting_input': '等待输入',
  'run.cancel_requested': '已请求取消',
  'run.finished': '完成',
  'run.failed': '失败',
  'run.cancelled': '已取消',
}

export function RunTimeline({
  runId,
  afterSeq = 0,
  onEvent,
}: {
  runId: string
  afterSeq?: number
  onEvent?: (event: RunEvent) => void
}) {
  const [events, setEvents] = useState<RunEvent[]>([])
  const [ended, setEnded] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [reconnecting, setReconnecting] = useState(false)
  const onEventRef = useRef(onEvent)
  onEventRef.current = onEvent

  useEffect(() => {
    const controller = new AbortController()
    setEvents([])
    setEnded(false)
    setError(null)
    setReconnecting(false)

    void subscribeRun(runId, afterSeq, {
      onEvent: (event) => {
        if (controller.signal.aborted) return
        setReconnecting(false)
        setEvents((current) => [...current, event])
        onEventRef.current?.(event)
        if (TERMINAL_EVENTS.has(event.event_type)) {
          setEnded(true)
        }
      },
      onGap: () => setReconnecting(true),
      onError: (caught) => setError(caught),
      onEnded: () => setEnded(true),
      onParked: () => setReconnecting(false),
      signal: controller.signal,
    })

    return () => controller.abort()
  }, [runId, afterSeq])

  return <RunEventList events={events} ended={ended} reconnecting={reconnecting} error={error} />
}

export function RunEventList({ events, ended = false, reconnecting = false, error = null }: {
  events: RunEvent[]; ended?: boolean; reconnecting?: boolean; error?: Error | null
}) {
  return (
    <section className="panel">
      <h2>
        执行过程{' '}
        <span className="muted">
          {ended ? '（已结束）' : reconnecting ? '（重连中）' : '（进行中）'}
        </span>
      </h2>
      {error ? <p className="hint">事件流中断：{error.message}</p> : null}
      <ol className="timeline">
        {events.map((event) => (
          <li key={event.seq} className={`timeline__item timeline__item--${event.event_type}`}>
            <span className="timeline__seq">#{event.seq}</span>
            <span className="timeline__type">{EVENT_LABELS[event.event_type] ?? event.event_type}</span>
            <span className="timeline__payload">{summarize(event)}</span>
          </li>
        ))}
        {events.length === 0 && !ended ? <li className="hint">等待事件…</li> : null}
      </ol>
    </section>
  )
}

function summarize(event: RunEvent): string {
  const payload = event.payload ?? {}
  if (typeof payload.message === 'string' && payload.message) {
    return payload.message
  }
  if (typeof payload.step_id === 'string') {
    return `步骤 ${payload.step_id}`
  }
  if (typeof payload.status === 'string') {
    return `状态 ${payload.status}`
  }
  if (typeof payload.count === 'number') {
    return `${payload.count} 条`
  }
  return ''
}

export { EVENT_LABELS }
