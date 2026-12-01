import { useEffect, useRef, useState } from 'react'
import { listReaderConversations, readReaderConversation, type ReaderConversationSummary, type SavedReaderTurn } from '../../api/readerTurns'
import { OperationError } from '../runs/RunViews'

export function ReaderHistoryPanel({project, paper, version, restore, close}: {
  project: string; paper: string; version: string; restore: (turns: SavedReaderTurn[]) => void; close: () => void
}) {
  const [items, setItems] = useState<ReaderConversationSummary[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const selection = useRef<AbortController | null>(null)
  const dismiss = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const abort = new AbortController()
    dismiss.current?.focus({preventScroll:true})
    setError(null)
    void listReaderConversations(project,paper,version,abort.signal)
      .then(response => {if (!abort.signal.aborted) setItems(response.items)})
      .catch(reason => {if (!abort.signal.aborted) setError(reason)})
    return () => {abort.abort(); selection.current?.abort()}
  }, [project,paper,version,attempt])

  async function open(conversation: string, tip: string) {
    selection.current?.abort()
    const abort = new AbortController()
    selection.current = abort
    setBusy(tip); setError(null)
    try {
      const turns = await readReaderConversation(project,paper,version,conversation,tip,abort.signal)
      if (!abort.signal.aborted) restore(turns)
    } catch (reason) {
      if (!abort.signal.aborted) setError(reason)
    } finally {
      if (!abort.signal.aborted) setBusy(null)
    }
  }
  return <section className="reader-archive" aria-label="历史对话" onKeyDown={event=>{
    if (event.key === 'Escape') {event.preventDefault(); close()}
  }}>
    <header><strong>历史对话</strong><button ref={dismiss} type="button" className="reader-chat__text-action" onClick={close}>关闭</button></header>
    <div className="reader-archive__list">
      {error != null && <><OperationError error={error} label="读取历史对话失败"/>{!items && <button type="button"
        className="reader-chat__text-action" onClick={()=>setAttempt(n=>n+1)}>重试读取</button>}</>}
      {!error && !items && <p role="status">正在读取历史对话…</p>}
      {items?.length === 0 && <p>这个论文版本还没有保存的阅读对话。</p>}
      {items?.map(item => <article className="reader-archive__entry" key={item.conversation_id}>
        <time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleString('zh-CN',{dateStyle:'medium', timeStyle:'short'})}</time>
        <h3>{item.first_question}</h3>
        {item.latest_question !== item.first_question && <p>最近提问 · {item.latest_question}</p>}
        {item.branches.length > 1 ? <div className="reader-archive__branches"><span>选择要继续的分支</span>
          {item.branches.map(branch=><button key={branch.run_id} type="button" disabled={busy === branch.run_id}
            onClick={()=>void open(item.conversation_id,branch.run_id)}>{branch.question}</button>)}</div>
        : <button type="button" disabled={busy === item.latest_run_id} onClick={()=>void open(item.conversation_id,item.latest_run_id)}>打开对话</button>}
      </article>)}
      {busy && <p role="status">正在恢复对话…</p>}
    </div>
  </section>
}
