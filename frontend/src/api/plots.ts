/** Dataset upload and figure generation endpoints. */

import { apiRequest } from './client'
import type { components } from './generated'

export type DatasetSummary = components['schemas']['DatasetSummary']
export type PlotArtifacts = components['schemas']['PlotArtifacts']

export type ChartType = 'bar' | 'line' | 'scatter' | 'box'
export type Aggregation = 'none' | 'mean' | 'sum' | 'count'
export type ErrorBar = 'none' | 'std' | 'sem'

export interface PlotRequestView {
  dataset_id: string
  chart_type: ChartType
  x?: string
  y?: string
  aggregation: Aggregation
  error_bar: ErrorBar
  title?: string
  units?: string
}

export function uploadDataset(
  projectId: string,
  file: File,
  sourceKind: string = 'uploaded',
): Promise<DatasetSummary> {
  const form = new FormData()
  form.append('file', file)
  form.append('source_kind', sourceKind)
  return apiRequest<DatasetSummary>(`/api/v1/projects/${projectId}/datasets`, {
    method: 'POST',
    body: form,
  })
}

export function createPlot(projectId: string, request: PlotRequestView): Promise<PlotArtifacts> {
  return apiRequest<PlotArtifacts>(`/api/v1/projects/${projectId}/plots`, {
    method: 'POST',
    body: request,
  })
}

export function artifactUrl(projectId: string, artifactId: string): string {
  return `/api/v1/projects/${projectId}/artifacts/${artifactId}`
}

/** Column names of a dataset, from the inferred schema. */
export function columnNames(dataset: DatasetSummary): string[] {
  return dataset.schema.columns.map((column) => column.name)
}

export function numericColumns(dataset: DatasetSummary): string[] {
  return dataset.schema.columns
    .filter((column) => column.type === 'number')
    .map((column) => column.name)
}

export type DatasetPreview = components['schemas']['DatasetPreview']
export function previewDataset(projectId: string, datasetId: string): Promise<DatasetPreview> {
  return apiRequest<DatasetPreview>(`/api/v1/projects/${projectId}/datasets/${datasetId}/preview?limit=5`)
}
