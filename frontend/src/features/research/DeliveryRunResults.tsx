import { useEffect, useState } from 'react'
import { getRunStep, type RunStepDetail } from '../../api/runs'
import type { components } from '../../api/generated'
import type { RunController } from '../runs/useRunController'
import { artifactUrl } from '../../api/research'

/** Result identities come from the owned exact attempt, never the project latest. */
export function DeliveryRunResults({ controller }: { controller: RunController }) {
  const { run, steps, runVerified } = controller
  const [details, setDetails] = useState<RunStepDetail[]>([]), [error, setError] = useState('')
  const signature = steps.map(row => `${row.id}:${row.status}`).join(',')
  useEffect(() => {
    const abort = new AbortController(); setDetails([]); setError('')
    if (!runVerified || !run?.task_type.startsWith('delivery.')) return
    const rows = steps.filter(row => ['review.build', 'report.export'].includes(row.skill_id) && ['succeeded', 'partial'].includes(row.status))
    void Promise.all(rows.map(async row => {
      const detail = await getRunStep(run.run_id, row.step_id, row.attempt, abort.signal)
      if (detail.run_id !== run.run_id || detail.id !== row.id || detail.result_ref !== row.result_ref || detail.skill_id !== row.skill_id || detail.attempt !== row.attempt || detail.step_id !== row.step_id) throw new Error('交付结果身份不匹配')
      return detail
    })).then(value => { if (!abort.signal.aborted) setDetails(value) }).catch(caught => { if (!abort.signal.aborted) setError(String(caught)) })
    return () => abort.abort()
  // Rows are persisted immutable attempts; signature fences replacement reads.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run?.run_id, runVerified, signature])
  if (!runVerified || !run?.task_type.startsWith('delivery.')) return null
  const recipe = run.accepted_input?.delivery_options?.delivery_recipe
  return <section className="panel"><h2>交付结果</h2><p>任务状态：{run.status}；仅展示此任务已持久化且身份匹配的结果。</p>
    {error && <p role="alert">{error}</p>}
    {steps.filter(row => row.skill_id === 'graph.build' && row.result_ref && ['succeeded', 'partial'].includes(row.status)).map(row => <p key={row.id}><a href={`#/projects/${run.project_id}/graph?${new URLSearchParams({ run: run.run_id, step: row.step_id, attempt: String(row.attempt), result: row.result_ref! })}`}>查看固定图谱结果</a></p>)}
    {details.map(row => {
      const result = row.result as Record<string, unknown> | null
      if (!result) return <p key={row.id}>该尝试结果不可用，产物可在步骤详情检查。</p>
      const data = result.data ?? result
      if (row.skill_id === 'review.build') {
        const review = data as components['schemas']['ReviewDocument']
        if (review.project_id !== run.project_id || !review.review_id || !Number.isInteger(review.revision)) return <p role="alert" key={row.id}>综述结果身份不匹配</p>
        return <p key={row.id}><a href={`#/projects/${run.project_id}/review?review=${encodeURIComponent(review.review_id)}&revision=${review.revision}`}>查看固定综述：第 {review.revision} 版</a></p>
      }
      const exported = data as components['schemas']['ExportResult']
      if (recipe?.kind !== 'review_export' || exported.source_review?.review_id !== recipe.review_id || exported.source_review.revision !== recipe.review_revision || exported.validated_sha256 !== recipe.expected_review_sha256) return <p role="alert" key={row.id}>导出结果与原选择不匹配</p>
      return <div key={row.id}><p>已导出第 {recipe.review_revision} 版 · {recipe.review_id}</p>
        {Object.entries(exported.artifact_ids ?? {}).filter(([, id]) => row.artifact_ids?.includes(id)).map(([format, id]) => <a className="button" key={format} href={artifactUrl(run.project_id, id)} download>{format}</a>)}
        {exported.pdf_unavailable_reason && <p>PDF 未生成：{exported.pdf_unavailable_reason}</p>}
        {exported.warnings?.map((warning, i) => <p key={i}>{warning}</p>)}
      </div>
    })}
  </section>
}
