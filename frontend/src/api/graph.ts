/** Knowledge-graph read endpoint. */

import { apiRequest } from './client'
import type { components } from './generated'

export type KnowledgeGraph = components['schemas']['KnowledgeGraph']
export const ENTITY_LABELS: Record<string, string> = { Paper: '论文', Method: '方法', Dataset: '数据集', Metric: '指标', Task: '任务' }
export const RELATION_LABELS: Record<string, string> = { PROPOSES: '提出', USES: '使用', EVALUATES_ON: '评测于', REPORTS_METRIC: '报告指标', ADDRESSES: '解决', CITES: '引用', EXTENDS: '扩展' }
export const GRAPH_STATUS: Record<string, string> = { proposed: '待核对', confirmed: '已确认', merged: '已合并' }
export type RunGraphSnapshot = components['schemas']['RunGraphSnapshot']
export function getRunGraph(projectId: string, runId: string, stepId: string, attempt: number, resultRef: string, signal?: AbortSignal): Promise<RunGraphSnapshot> {
  return apiRequest(`/api/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/graph?${new URLSearchParams({ step_id: stepId, attempt: String(attempt), result_ref: resultRef })}`, { signal })
}

export function getGraph(projectId: string, signal?: AbortSignal): Promise<KnowledgeGraph> {
  return apiRequest<KnowledgeGraph>(`/api/v1/projects/${projectId}/graph`, { signal })
}

export function nodesByType(graph: KnowledgeGraph): Array<[string, number]> {
  const counts = new Map<string, number>()
  for (const node of graph.nodes ?? []) {
    counts.set(node.type, (counts.get(node.type) ?? 0) + 1)
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1])
}

export function nodeLabel(graph: KnowledgeGraph, nodeId: string): string {
  const node = (graph.nodes ?? []).find((item) => item.node_id === nodeId)
  return node ? `${node.label}（${ENTITY_LABELS[node.type] ?? node.type}）` : nodeId.slice(0, 8)
}
