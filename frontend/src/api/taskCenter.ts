import { apiRequest } from './client'
import type { components } from './generated'

export type TaskCenterPage = components['schemas']['TaskCenterResponse']
export type TaskCenterItem = components['schemas']['TaskCenterItem']
export type TaskCenterAction = components['schemas']['TaskCenterAction']

export async function listProjectTasks(projectId: string, filters: string, cursor: string | null, signal: AbortSignal) {
  const query = new URLSearchParams(filters)
  if (cursor) query.set('cursor', cursor)
  const page = await apiRequest<TaskCenterPage>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/task-center?${query}`, { signal },
  )
  if (page.project_id !== projectId) throw new Error('任务列表项目归属不匹配')
  return page
}
