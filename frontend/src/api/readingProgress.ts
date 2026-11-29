import { apiRequest } from './client'

export interface ReadingRange {
  block_id: string
  page_index: number
  section_path: string
  start_char: number
  end_char: number
  reason?: string
}

export interface FullReadCoverage {
  reading_mode: string
  processed_sections: number
  total_sections: number
  processed_source_chars: number
  total_source_chars: number
  source_char_ratio: number
  pending_ranges?: ReadingRange[]
  failed_ranges?: ReadingRange[]
  excluded_counts?: Record<string,number>
  excluded_ranges?: ReadingRange[]
  uncertain_classification?: string[]
  document_total_chars?: number
  next_batch?: {batch_id:string;section_path:string}|null
  failed_batches?: number
  section_progress?: {section_path:string;processed_chars:number;total_chars:number}[]
  current_round?: number
  completed_batches?: number
  total_batches?: number
  calls_used?: number
  call_limit?: number
  synthesis_status?: string
  stop_reason?: string
}
export interface ReadingProgress {
  run_id: string
  paper_id: string
  document_version_id: string
  project_id: string
  status: string
  can_continue: boolean
  continuation_token?: string | null
  coverage_details: FullReadCoverage | null
}

export function readProgress(project:string, paper:string, version:string, run:string|undefined, signal:AbortSignal) {
  const path = run ? '/api/v1/runs/'+encodeURIComponent(run)+'/reading-progress' :
    '/api/v1/projects/'+encodeURIComponent(project)+'/papers/'+encodeURIComponent(paper)+'/reading-progress?'+new URLSearchParams({document_version_id:version})
  return apiRequest<ReadingProgress|null>(path,{signal}).then(progress=>{
    if (progress && ((run && progress.run_id !== run) || progress.project_id !== project ||
      progress.paper_id !== paper || progress.document_version_id !== version)) throw new Error('精读进度与当前论文、版本或任务不符')
    return progress
  })
}

export function continueReading(run:string, token:string) {
  return apiRequest<{run_id:string;status:string}>('/api/v1/runs/'+encodeURIComponent(run)+'/continue-reading',{
    method:'POST',body:{continuation_token:token},
  })
}
