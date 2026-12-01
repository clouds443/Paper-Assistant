import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { EvidenceRef } from '../../api/endpoints'
import { regenerateReaderAnswer } from '../../api/runs'
import { ReaderHistoryPanel } from './ReaderHistoryPanel'
import { OperationError } from '../runs/RunViews'
import { useRunController } from '../runs/useRunController'
import { ReaderChatReply, isFinished } from './ReaderChatReply'
import { freshConversation, matchesReader, useReaderChatSession, type AnswerMode, type ReaderTurn } from './readerChatSession'
import type { ResearchContext } from './researchSelection'
import './reader-chat.css'

interface Props {
  project: string
  context: ResearchContext
  available: boolean
  onClearPick: () => void
  onEvidence?: (ref: EvidenceRef) => void
  evidenceVisit?: string
}

function Glyph({name}: {name: 'plus' | 'send' | 'page' | 'selection' | 'chevron' | 'chat'}) {
  const paths = {
    plus:'M12 5v14M5 12h14', send:'M12 19V5m-7 7 7-7 7 7',
    page:'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6',
    selection:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5M9 12h6',
    chevron:'m6 9 6 6 6-6', chat:'M20 12a8 8 0 0 1-8 8H4l1.5-4A8 8 0 1 1 20 12Z',
  }
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"
    strokeLinejoin="round" aria-hidden="true" focusable="false"><path d={paths[name]}/></svg>
}

/** The spacer stays in the reader column. Its exact height includes the open answer panel and keyboard inset. */
export function useDockGeometry() {
  const spacer = useRef<HTMLDivElement>(null), frame = useRef<HTMLElement>(null)
  useLayoutEffect(() => {
    const anchor = spacer.current, dock = frame.current
    if (!anchor || !dock) return
    const viewport = window.visualViewport
    function measure() {
      if (!anchor || !dock) return
      const bounds = anchor.getBoundingClientRect()
      const inset = viewport ? Math.max(0, window.innerHeight - viewport.offsetTop - viewport.height) : 0
      anchor.style.setProperty('--dock-left', bounds.left + 'px')
      anchor.style.setProperty('--dock-width', bounds.width + 'px')
      anchor.style.setProperty('--keyboard-inset', inset + 'px')
      anchor.style.setProperty('--visible-height', (viewport?.height ?? window.innerHeight) + 'px')
      const reserve = Math.ceil(dock.getBoundingClientRect().height + inset) + 'px'
      anchor.style.height = reserve
      document.documentElement.style.setProperty('--reader-chat-reserve', reserve)
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(anchor)
    observer?.observe(dock)
    viewport?.addEventListener('resize', measure)
    viewport?.addEventListener('scroll', measure)
    window.addEventListener('resize', measure)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', measure)
      viewport?.removeEventListener('resize', measure)
      viewport?.removeEventListener('scroll', measure)
      document.documentElement.style.removeProperty('--reader-chat-reserve')
    }
  }, [])
  return {spacer, frame}
}

export function ReaderChatDock(props: Props) {
  const scope = JSON.stringify([props.project, props.context.paper_id, props.context.document_version_id])
  return <ScopedReaderChat key={scope} {...props} scope={scope}/>
}

function ScopedReaderChat({project, context, available, onClearPick, onEvidence, evidenceVisit, scope}: Props & {scope: string}) {
  const session = useReaderChatSession(scope)
  const {draft, mode, turns} = session.data
  const [sourcePanel, setSourcePanel] = useState<{visit: string; open: boolean} | null>(null)
  const expanded = evidenceVisit ? sourcePanel?.visit === evidenceVisit && sourcePanel.open : session.data.expanded
  const latest = turns.at(-1)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const regeneration = useRef<AbortController | null>(null)
  const [regenerating, setRegenerating] = useState(false)
  const [regenerateError, setRegenerateError] = useState<unknown>(null)
  useEffect(() => () => regeneration.current?.abort(), [])
  const controller = useRunController({
    projectId:project, runId:latest?.runId, rehydrate:false, createSlot:'reader.chat:' + scope, isolatedActive:true,
    onCreateConfirmed: (receipt, operation) => {
      const body = operation.body
      if (!matchesReader(body, context)) throw new Error('提交收据与当前论文版本不匹配。')
      session.save(current => {
        if (current.turns.some(row => row.runId === receipt.runId)) return current
        return {...current, expanded:true, evidenceReturn:undefined, draft: current.draft.trim() === operation.body.message ? '' : current.draft,
          turns:[...current.turns, {runId:receipt.runId, question:body.message, mode:body.options.reader_turn.mode,
            pageIndex:body.options.research_context.page_index, request:body}]}
      }, true)
      if (evidenceVisit) setSourcePanel({visit:evidenceVisit, open:true})
    },
  })
  const run = controller.run?.run_id === latest?.runId && controller.run?.task_type === 'research.question' ? controller.run : null
  const verified = !!run && controller.runVerified
  const runError = run?.error?.message
  const errorCode = run?.error?.code
  const save = session.save
  const rememberSummary = useCallback((runId: string, summary: string) => {
    save(current => {
      const turn = current.turns.find(item => item.runId === runId)
      if (!turn || turn.trailSummary === summary) return current
      return {...current, turns:current.turns.map(item => item === turn ? {...item, trailSummary:summary} : item)}
    })
  }, [save])
  useEffect(() => {
    if (!verified || !run || !isFinished(run.status) || (latest?.status === run.status && latest?.error === runError && latest?.errorCode === errorCode)) return
    save(current => ({ ...current, turns:current.turns.map(turn => turn.runId === run.run_id
      ? {...turn, status:run.status, error:runError, errorCode} : turn) }))
  }, [verified, run, latest, runError, errorCode, save])

  const input = useRef<HTMLTextAreaElement>(null)
  const composing = useRef(false)
  const {spacer, frame} = useDockGeometry()
  const transcript = useRef<HTMLDivElement>(null)
  const atEnd = useRef(true)
  const returnPosition = useRef(session.data.evidenceReturn)
  returnPosition.current = session.data.evidenceReturn
  const replyId = useId(), menuId = useId(), lengthHint = useId()
  const [menuOpen, setMenuOpen] = useState(false)
  const actions = useRef<HTMLDivElement>(null), toggle = useRef<HTMLButtonElement>(null)
  const picked = !!(context.block_id || context.selected_text || context.source_bbox)
  const pending = controller.pendingCreate
  const pendingHere = matchesReader(pending?.body, context)
  const creating = controller.operations.create.busy || regenerating
  const running = !!latest && (!verified || !isFinished(run.status))
  const question = draft.trim()
  const tooLong = mode === 'quick' && Array.from(question).length > 2000
  const canCreate = !archiveOpen && available && !creating && !pending && !running && !session.error && !controller.storageError
  const disabled = !canCreate || !question || tooLong
  useLayoutEffect(() => {
    const node = input.current
    if (!node) return
    node.style.height = 'auto'
    node.style.height = node.scrollHeight + 'px'
  }, [draft])
  useLayoutEffect(() => {
    const panel = transcript.current
    if (!expanded || archiveOpen || !panel) return
    let restore = evidenceVisit ? undefined : returnPosition.current
    atEnd.current = !restore
    const follow = () => {
      const turn = restore && Array.from(panel.querySelectorAll<HTMLElement>('[data-reader-turn]'))
        .find(node => node.dataset.readerTurn === restore?.runId)
      if (turn && restore) {
        panel.scrollTop += turn.getBoundingClientRect().top - panel.getBoundingClientRect().top - restore.offset
      } else if (atEnd.current) panel.scrollTop = panel.scrollHeight
    }
    const release = () => {
      if (!restore) return
      restore = undefined
      save(current => current.evidenceReturn ? {...current, evidenceReturn:undefined} : current)
    }
    panel.addEventListener('pointerdown', release)
    panel.addEventListener('wheel', release)
    panel.addEventListener('keydown', release)
    follow()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(follow)
    if (panel.firstElementChild) observer?.observe(panel.firstElementChild)
    return () => {
      observer?.disconnect()
      panel.removeEventListener('pointerdown', release)
      panel.removeEventListener('wheel', release)
      panel.removeEventListener('keydown', release)
    }
  }, [expanded, latest?.runId, evidenceVisit, save, archiveOpen])
  useEffect(() => {
    if (!menuOpen) return
    const closeOutside = (event: PointerEvent) => {
      if (!actions.current?.contains(event.target as Node)) setMenuOpen(false)
    }
    document.addEventListener('pointerdown', closeOutside)
    return () => document.removeEventListener('pointerdown', closeOutside)
  }, [menuOpen])

  async function regenerate(turn: ReaderTurn) {
    if (!canCreate || regeneration.current || turns.some(row => row.regeneratedFrom === turn.runId)) return
    const abort = new AbortController()
    regeneration.current = abort
    setRegenerating(true)
    setRegenerateError(null)
    try {
      const receipt = await regenerateReaderAnswer(turn.runId, abort.signal)
      if (abort.signal.aborted) return
      if (receipt.project_id !== project || receipt.task_type !== 'research.question' || !receipt.run_id || receipt.run_id === turn.runId) {
        throw new Error('重新生成的回执与本轮任务不匹配。')
      }
      save(current => current.turns.some(item => item.runId === receipt.run_id) ? current : {...current,
        expanded:true, evidenceReturn:undefined, turns:[...current.turns, {runId:receipt.run_id,
          pageIndex:turn.pageIndex, mode:turn.mode, question:turn.question, request:turn.request, regeneratedFrom:turn.runId}]}, true)
    } catch (reason) {
      if (!abort.signal.aborted) setRegenerateError(reason)
    } finally {
      regeneration.current = null
      if (!abort.signal.aborted) setRegenerating(false)
    }
  }
  function submit() {
    if (disabled || composing.current) return
    const parent = [...turns].reverse().find(turn => turn.status === 'succeeded' || turn.status === 'partial'
      || (turn.runId === run?.run_id && (run?.status === 'succeeded' || run?.status === 'partial')))
    void controller.create({ task_type:'research.question', message:question, paper_ids:[context.paper_id], dataset_ids:[],
      options:{research_context:context, reader_turn:{mode, ...(parent && {previous_run_id:parent.runId})}} })
  }
  function newChat() {
    if (creating || pending) return
    controller.newTask()
    setArchiveOpen(false)
    session.save(() => ({...freshConversation(), mode}))
    setMenuOpen(false)
    input.current?.focus({preventScroll:true})
  }
  const lastSequence = Math.max(run?.last_event_seq ?? 0,
    ...controller.events.filter(event => event.event_type === 'research.decision').slice(-1).map(event => event.seq))
  return <div ref={spacer} className="reader-chat">
    <section ref={frame} className="reader-chat__frame" aria-label="阅读对话">
      <div className="reader-chat__shell">
        {archiveOpen && <ReaderHistoryPanel project={project} paper={context.paper_id} version={context.document_version_id}
          close={() => {setArchiveOpen(false); toggle.current?.focus({preventScroll:true})}}
          restore={saved => {
            if (creating || pending) return
            session.save(current => ({...current, expanded:true, evidenceReturn:undefined,
              turns:saved.map(turn => ({
                ...current.turns.find(item => item.runId === turn.run_id),
                runId:turn.run_id, question:turn.question, mode:turn.mode,
                pageIndex:turn.page_index, status:turn.status, errorCode:turn.error_code ?? undefined,
                recall:turn.recall ?? [], clarification:turn.clarification,
              }))}), true)
            if (evidenceVisit) setSourcePanel({visit:evidenceVisit, open:true})
            setArchiveOpen(false)
            input.current?.focus({preventScroll:true})
          }}/>}
        {!archiveOpen && !!turns.length && <div className="reader-chat__conversation">
          <button type="button" className="reader-chat__toggle" aria-label={expanded ? '收起对话' : '展开对话'}
            aria-expanded={expanded} aria-controls={replyId} onClick={() => {
              if (evidenceVisit) setSourcePanel({visit:evidenceVisit, open:!expanded})
              else session.save(s => ({...s, expanded:!expanded}))
            }}>
            <Glyph name="chat"/><span>阅读对话</span><span className="reader-chat__count">{turns.length} 轮</span>
            <span className="reader-chat__collapse"><Glyph name="chevron"/></span>
          </button>
          {expanded && <div id={replyId} className="reader-chat__history" ref={transcript} tabIndex={0} role="region" aria-label="对话记录"
            onScroll={event => { const panel = event.currentTarget; atEnd.current = panel.scrollHeight - panel.clientHeight - panel.scrollTop < 32 }}>
            <div>{turns.map(turn => {
              const active = turn === latest
              const snapshot: ReaderTurn = active && run ? {...turn, status:run.status, error:runError, errorCode} : turn
              const request = turn.request
              return <ReaderChatReply key={turn.runId} turn={snapshot} project={project} sequence={active ? lastSequence : 0}
                active={active} currentRun={active ? run : null} currentSteps={active ? controller.steps : []}
                events={active ? controller.events : []} readError={active ? controller.operations.read.error : null}
                refreshRun={controller.refresh} rememberSummary={rememberSummary} verified={active ? verified : isFinished(turn.status)}
                toggleTrail={() => {
                  atEnd.current = false
                  session.save(s => ({...s, evidenceReturn:undefined, turns:s.turns.map(t => t.runId === turn.runId ? {...t,trailOpen:!t.trailOpen} : t)}))
                }}
                version={context.document_version_id} regenerate={() => void regenerate(turn)}
                regenerated={turns.some(item => item.regeneratedFrom === turn.runId)}
                onEvidence={onEvidence && (ref => {
                  const panel = transcript.current
                  const article = Array.from(panel?.querySelectorAll<HTMLElement>('[data-reader-turn]') ?? [])
                    .find(node => node.dataset.readerTurn === turn.runId)
                  if (panel && article) {
                    const offset = article.getBoundingClientRect().top - panel.getBoundingClientRect().top
                    session.save(s => ({...s, evidenceReturn:{runId:turn.runId, offset}}))
                  }
                  onEvidence(ref)
                })}
                canRetry={canCreate} canReplay={matchesReader(request, context)} retry={() => {
                  if (!canCreate) return
                  if (matchesReader(request, context)) void controller.create(request)
                  else {
                    session.save(s => ({...s, draft:turn.question, mode:turn.mode}))
                    input.current?.focus({preventScroll:true})
                  }
                }}/>
            })}
              {(controller.operations.read.error || controller.operations.sse.error) ? <div className="reader-chat__notice">
                <OperationError error={controller.operations.read.error || controller.operations.sse.error} label="更新任务状态失败"/>
                <button type="button" className="reader-chat__text-action" onClick={() => void controller.refresh()}>重试更新状态</button>
              </div> : null}
            </div>
          </div>}
        </div>}
        {(!!pending || !!controller.storageError || !!session.error) && <div className="reader-chat__notice">
          {pending && <p role="status">{creating ? '正在提交' : '提交待确认'} · {pending.body.message}</p>}
          <OperationError error={controller.operations.create.error} label="提交失败"/>
          <OperationError error={controller.storageError || session.error} label="无法保存或读取本地记录"/>
          {!creating && pending && <div>
            {pendingHere && <button type="button" className="reader-chat__text-action" onClick={() => void controller.retryCreate()}>重试原提交</button>}
            <button type="button" className="reader-chat__text-action" onClick={() => {
              session.save(s => ({...s, draft:s.draft || pending.body.message})); controller.newTask()
            }}>放弃待确认提交</button>
          </div>}
        </div>}
        <OperationError error={regenerateError} label="重新生成回答失败"/>
        <form className="reader-chat__composer" onSubmit={event => {event.preventDefault(); submit()}}>
          {tooLong && <p id={lengthHint} className="reader-chat__length" role="status">快速问答最多支持 2000 字，可精简问题或切换到研究模式。</p>}
          <textarea ref={input} rows={1} maxLength={8000} aria-label="向论文提问" placeholder={picked ? '询问所选内容…' : '向这篇论文提问…'}
            aria-invalid={tooLong || undefined} aria-describedby={tooLong ? lengthHint : undefined}
            value={draft} onChange={event => session.save(s => ({...s, draft:event.target.value}))}
            onCompositionStart={() => { composing.current = true }} onCompositionEnd={() => { composing.current = false }}
            onBlur={() => { composing.current = false }}
            onKeyDown={event => {
              if (window.innerWidth <= 640 || window.matchMedia?.('(pointer: coarse)').matches) return
              if (event.key === 'Enter' && !event.shiftKey && !composing.current && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
                event.preventDefault()
                if (!event.repeat) submit()
              }
            }}/>
          <div className="reader-chat__tools">
            <div className="reader-chat__more" ref={actions} onBlur={event => {
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setMenuOpen(false)
            }} onKeyDown={event => {
              if (event.key === 'Escape' && menuOpen) { event.preventDefault(); setMenuOpen(false); toggle.current?.focus() }
            }}>
              <button ref={toggle} type="button" className="reader-chat__icon-button" aria-label="更多对话操作" title="更多对话操作"
                aria-expanded={menuOpen} aria-controls={menuId} onClick={() => setMenuOpen(value => !value)}><Glyph name="plus"/></button>
              {menuOpen && <div className="reader-chat__menu" id={menuId} role="group" aria-label="对话操作">
                <button type="button" disabled={creating || !!pending} onClick={() => {setMenuOpen(false); setArchiveOpen(true)}}><Glyph name="chat"/>历史对话</button>
                <button type="button" disabled={creating || !!pending} onClick={newChat}><Glyph name="chat"/>新对话</button>
                {picked && <button type="button" onClick={() => {onClearPick(); setMenuOpen(false); input.current?.focus({preventScroll:true})}}>
                  <Glyph name="page"/>改为本页</button>}
              </div>}
            </div>
            <label className="reader-chat__mode"><select aria-label="回答模式" value={mode} onChange={event => {
              const value = event.target.value as AnswerMode
              session.save(s => ({...s, mode:value}))
            }}><option value="research">研究</option><option value="quick">快速问答</option></select><Glyph name="chevron"/></label>
            <span className="reader-chat__scope" title={context.selected_text || undefined}>
              <Glyph name={picked ? 'selection' : 'page'}/><span>{picked ? `已选区域 · 原文第 ${context.page_index + 1} 页` : `按原文第 ${context.page_index + 1} 页查阅`}</span>
            </span>
            <button className="reader-chat__send" type="submit" aria-label="发送问题" title="发送问题" disabled={disabled}><Glyph name="send"/></button>
          </div>
        </form>
      </div>
    </section>
  </div>
}
