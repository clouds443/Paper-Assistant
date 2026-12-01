import { useCallback, useRef, useState } from 'react'
import type { CreateBody, RunSummary } from '../../api/runs'
import type { RecalledTurn } from '../../api/readerTurns'
import type { ResearchContext } from './researchSelection'

export type AnswerMode = 'quick' | 'research'
export type ReaderTurn = {
  runId: string
  question: string
  mode: AnswerMode
  pageIndex: number
  status?: RunSummary['status']
  trailOpen?: boolean
  trailSummary?: string
  recall?: RecalledTurn[]
  clarification?: string | null
  errorCode?: string
  regeneratedFrom?: string
  error?: string
  request?: CreateBody
}
type Conversation = {draft: string; mode: AnswerMode; expanded: boolean; turns: ReaderTurn[];
  evidenceReturn?: {runId: string; offset: number}}
export const freshConversation = (): Conversation => ({draft:'', mode:'research', expanded:false, turns:[]})
const validMode = (value: unknown): value is AnswerMode => value === 'quick' || value === 'research'
type ReaderRequest = CreateBody & {options: {research_context: ResearchContext; reader_turn:{mode:AnswerMode; previous_run_id?:string}}}
export function matchesReader(body: CreateBody | undefined, context: ResearchContext): body is ReaderRequest {
  const source = body?.options?.research_context as Partial<ResearchContext> | undefined
  const turn = body?.options?.reader_turn as {mode?: unknown} | undefined
  return body?.task_type === 'research.question' && typeof body.message === 'string' && !!body.message.trim()
    && body.paper_ids?.length === 1 && body.paper_ids[0] === context.paper_id && body.dataset_ids?.length === 0
    && source?.paper_id === context.paper_id && source.document_version_id === context.document_version_id
    && Number.isInteger(source.page_index) && validMode(turn?.mode)
}
function validTurn(value: unknown): value is ReaderTurn {
  return !!value && typeof value === 'object' && 'runId' in value && typeof value.runId === 'string'
    && 'question' in value && typeof value.question === 'string' && 'mode' in value && validMode(value.mode)
    && 'pageIndex' in value && Number.isInteger(value.pageIndex)
}
function loadConversation(key: string): {data: Conversation; error: unknown} {
  try {
    const saved = sessionStorage.getItem(key)
    if (!saved) return { data:freshConversation(), error:null }
    const value = JSON.parse(saved)
    if (typeof value?.draft !== 'string' || typeof value.expanded !== 'boolean' || !validMode(value.mode)
      || !Array.isArray(value.turns) || !value.turns.every(validTurn)) throw new Error('本地对话记录格式异常。')
    return {data:value, error:null}
  } catch (error) { return { data:freshConversation(), error } }
}

/** The component is keyed by scope. Save the receipt synchronously before the POST retry key is released. */
export function useReaderChatSession(scope: string) {
  const key = 'paper-assistant:reader-chat:v1:' + scope
  const [saved, setSaved] = useState(() => loadConversation(key))
  const latest = useRef(saved)
  const save = useCallback((update: (current: Conversation) => Conversation, mustPersist = false) => {
    const data = update(latest.current.data)
    if (data === latest.current.data && !latest.current.error) return
    try {
      sessionStorage.setItem(key, JSON.stringify(data))
      latest.current = { data, error:null }
      setSaved(latest.current)
    } catch (error) {
      latest.current = {data: mustPersist ? latest.current.data : data, error}
      setSaved(latest.current)
      if (mustPersist) throw error
    }
  }, [key])
  return { ...saved, save }
}
