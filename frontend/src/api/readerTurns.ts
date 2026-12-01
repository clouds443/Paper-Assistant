import { apiRequest } from './client'
import type { components } from './generated'

export type RecalledTurn = components['schemas']['RecalledTurn']
export type SavedReaderTurn = components['schemas']['ReaderTurnView']
export type ReaderConversationSummary = components['schemas']['ConversationSummary']
const id = encodeURIComponent
const versionUrl = (project: string, paper: string, version: string) =>
  `/api/v1/projects/${id(project)}/papers/${id(paper)}/versions/${id(version)}`

function verify(view: SavedReaderTurn, project: string, paper: string, version: string, run: string) {
  if (!run || view.run_id !== run || view.project_id !== project || view.paper_id !== paper
    || view.document_version_id !== version || !Number.isInteger(view.page_index) || view.page_index < 0
    || !view.question?.trim() || !['quick','research'].includes(view.mode)) {
    throw new Error('保存的回答与指定任务、论文或版本不匹配。')
  }
  return view
}
export async function readReaderTurn(project: string, paper: string, version: string, run: string, signal: AbortSignal) {
  const view = await apiRequest<SavedReaderTurn>(`${versionUrl(project,paper,version)}/reader-turns/${id(run)}`, {signal})
  return verify(view,project,paper,version,run)
}
export async function listReaderConversations(project: string, paper: string, version: string, signal: AbortSignal) {
  return apiRequest<{items: ReaderConversationSummary[]}>(`${versionUrl(project,paper,version)}/reader-conversations`, {signal})
}
export async function readReaderConversation(project: string, paper: string, version: string, conversation: string, tip: string, signal: AbortSignal) {
  const result = await apiRequest<{conversation_id:string; turns:SavedReaderTurn[]}>(
    `${versionUrl(project,paper,version)}/reader-conversations/${id(conversation)}?run_id=${id(tip)}`, {signal})
  if (result.conversation_id !== conversation || result.turns.at(-1)?.run_id !== tip) throw new Error('读取的对话与选中的分支不匹配。')
  return result.turns.map(turn => verify(turn,project,paper,version,turn.run_id))
}
