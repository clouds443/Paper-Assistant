import { apiRequest } from './client'
import type { ProjectSummary } from './endpoints'

export function fetchProject(projectId: string, signal?: AbortSignal): Promise<ProjectSummary> {
  return apiRequest<ProjectSummary>(`/api/v1/projects/${encodeURIComponent(projectId)}`, { signal })
}
