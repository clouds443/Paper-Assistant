/**
 * SSE handling for run events: parse, de-duplicate by seq and detect gaps.
 *
 * The server persists every event before sending it, so a gap can always be
 * repaired by reconnecting with `after_seq`/`Last-Event-ID` from the last seq we
 * actually rendered. The client never invents progress.
 */

import { API_BASE_URL } from './client'

export interface RunEvent {
  run_id: string
  seq: number
  event_type: string
  payload: Record<string, unknown>
  schema_version: string
  timestamp: string
}

export interface SequencerResult {
  emit: RunEvent | null
  duplicate: boolean
  gap: { from: number; to: number } | null
}

/** Tracks the last rendered seq and reports duplicates and gaps. */
export class EventSequencer {
  private last = 0

  constructor(afterSeq = 0) {
    this.last = Math.max(0, afterSeq)
  }

  get lastSeq(): number {
    return this.last
  }

  accept(event: RunEvent): SequencerResult {
    if (event.seq <= this.last) {
      return { emit: null, duplicate: true, gap: null }
    }
    if (event.seq === this.last + 1) {
      this.last = event.seq
      return { emit: event, duplicate: false, gap: null }
    }
    return {
      emit: null,
      duplicate: false,
      gap: { from: this.last + 1, to: event.seq - 1 },
    }
  }

  /** Register a replayed event without emitting it again. */
  skipTo(seq: number): void {
    this.last = Math.max(this.last, seq)
  }
}

export function parseSseFrame(frame: string): RunEvent | null {
  const dataLines = frame
    .split(/\r?\n/)
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).replace(/^ /, ''))
  if (dataLines.length === 0) {
    return null
  }
  try {
    const parsed = JSON.parse(dataLines.join('\n')) as RunEvent
    if (typeof parsed.seq !== 'number' || typeof parsed.event_type !== 'string') {
      return null
    }
    return parsed
  } catch {
    return null
  }
}

export interface SubscribeOptions {
  onEvent: (event: RunEvent) => void
  onGap?: (gap: { from: number; to: number }) => void
  onError?: (error: Error) => void
  onEnded?: () => void
  onParked?: () => void
  signal?: AbortSignal
  retry?: {
    /** Maximum reconnects for this subscription, including sequence gaps. */
    maxRetries?: number
    initialDelayMs?: number
    maxDelayMs?: number
  }
}

/**
 * Subscribe to a run's event stream, replaying from `afterSeq` and switching to
 * a fresh connection after gaps, disconnects or nonterminal EOF. Only a
 * terminal event ends the run; exhausted retries report an error instead.
 */
export async function subscribeRun(
  runId: string,
  afterSeq: number,
  options: SubscribeOptions,
): Promise<void> {
  const sequencer = new EventSequencer(afterSeq)
  const maxRetries = options.retry?.maxRetries ?? 5
  const initialDelayMs = options.retry?.initialDelayMs ?? 250
  const maxDelayMs = options.retry?.maxDelayMs ?? 4000
  let retries = 0

  while (true) {
    if (options.signal?.aborted) {
      return
    }
    const controller = new AbortController()
    const onAbort = () => controller.abort()
    options.signal?.addEventListener('abort', onAbort, { once: true })
    let terminal = false
    let parked = false
    let failure = new Error('event stream ended before a terminal event')

    try {
      const response = await fetch(
        `${API_BASE_URL}/api/v1/runs/${runId}/events?after_seq=${sequencer.lastSeq}`,
        {
          headers: { Accept: 'text/event-stream' },
          signal: controller.signal,
        },
      )
      if (!response.ok || !response.body) {
        void response.body?.cancel().catch(() => {})
        throw new Error(`event stream failed with HTTP ${response.status}`)
      }

      await readSse(response.body, (frame) => {
        const event = parseSseFrame(frame)
        if (!event) {
          return true
        }
        const result = sequencer.accept(event)
        if (result.duplicate) {
          return true
        }
        if (result.gap) {
          options.onGap?.(result.gap)
          failure = new Error(`event stream sequence gap: ${result.gap.from}-${result.gap.to}`)
          return false
        }
        if (result.emit) {
          options.onEvent(result.emit)
          terminal = TERMINAL_EVENTS.has(result.emit.event_type)
          parked = result.emit.event_type === 'run.waiting_input'
        }
        return !terminal && !parked
      }, controller.signal)
    } catch (error) {
      if (options.signal?.aborted) {
        return
      }
      failure = error instanceof Error ? error : new Error(String(error))
    } finally {
      options.signal?.removeEventListener('abort', onAbort)
      controller.abort()
    }

    if (options.signal?.aborted) return
    if (terminal) {
      options.onEnded?.()
      return
    }
    if (parked) { options.onParked?.(); return }
    if (retries >= maxRetries) {
      options.onError?.(failure)
      return
    }
    const delay = Math.min(initialDelayMs * 2 ** retries, maxDelayMs)
    retries += 1
    await waitForRetry(delay, options.signal)
  }
}

/** Abort also clears the timer so unmounted subscribers leave no pending work. */
function waitForRetry(delay: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve()
      return
    }
    const finish = () => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, delay)
    signal?.addEventListener('abort', finish, { once: true })
  })
}

async function readSse(
  body: ReadableStream<Uint8Array>,
  onFrame: (frame: string) => boolean,
  signal: AbortSignal,
): Promise<void> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  // Cancel directly as well as aborting fetch: a reader may already have
  // buffered bytes, and cancellation must wake a pending read immediately.
  const cancel = () => { void reader.cancel().catch(() => {}) }
  signal.addEventListener('abort', cancel, { once: true })

  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read()
      if (signal.aborted) return
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
      let boundary = /\r?\n\r?\n/.exec(buffer)
      while (boundary) {
        const frame = buffer.slice(0, boundary.index)
        buffer = buffer.slice(boundary.index + boundary[0].length)
        if (signal.aborted || !onFrame(frame)) return
        boundary = /\r?\n\r?\n/.exec(buffer)
      }
      // SSE dispatch requires a blank line. A partial frame at EOF belongs to
      // the broken connection and must be replayed from the last emitted seq.
      if (done) return
    }
  } finally {
    signal.removeEventListener('abort', cancel)
    cancel()
    reader.releaseLock()
  }
}

export const TERMINAL_EVENTS = new Set([
  'run.finished',
  'run.failed',
  'run.cancelled',
])
