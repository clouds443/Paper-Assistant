import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'

import { getPaper, listPapers, type PaperSummary } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { TaskCreateForm } from './TaskCreateForm'
import { useRunController } from './useRunController'

const PARSED = new Set(['parsed', 'ready', 'partial'])

/** Dedicated creation page: pick papers from the project instead of typing IDs. */
export function RunCreatePage() {
  const { projectId = '' } = useParams()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const controller = useRunController({ projectId, rehydrate: false })
  const [papers, setPapers] = useState<PaperSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const paperParam = params.get('paper') ?? ''
  const preselect = paperParam.split(',').filter(Boolean)
  const version = preselect.length === 1 ? params.get('version') : null

  useEffect(() => {
    const abort = new AbortController()
    setLoading(true)
    setError(null)
    setPapers([])
    void listPapers(projectId, abort.signal, { limit: 50 })
      .then(async page => {
        const items = [...page.items]
        const missing = [...new Set(paperParam.split(',').filter(Boolean))]
          .filter(id => !items.some(paper => paper.paper_id === id))
        const additional = await Promise.all(missing.map(async id => {
          const paper = await getPaper(encodeURIComponent(id), abort.signal)
          if (paper.project_id !== projectId || paper.paper_id !== id) throw new Error('所选论文不属于当前项目')
          return paper
        }))
        if (abort.signal.aborted) return
        setPapers([...additional, ...items].filter(paper =>
          (version && paper.paper_id === paperParam) || PARSED.has(paper.versions[0]?.status ?? '')))
      })
      .catch(caught => {
        if (!abort.signal.aborted) setError(caught)
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false)
      })
    return () => abort.abort()
  }, [projectId, attempt, paperParam, version])

  return (
    <>
      <h1>发起新任务</h1>
      <p className="hint">
        选择论文、任务类型并写清要求；提交后可到
        <Link to={`/projects/${encodeURIComponent(projectId)}/runs`}>任务中心</Link>
        查看进度与结果。
      </p>
      {error ? (
        <ErrorPanel title="加载项目论文失败" error={error} onRetry={() => setAttempt(value => value + 1)} />
      ) : null}
      <section className="panel">
        <TaskCreateForm
          key={JSON.stringify([projectId, paperParam, version, params.get('reading_mode'), params.get('task')])}
          controller={controller}
          papers={papers}
          papersLoading={loading}
          preselect={preselect}
          readerVersion={version ? {paper:preselect[0], version} : undefined}
          initialFullDocument={!!version && params.get('reading_mode') === 'full_document'}
          initialTaskType={params.get('task') ?? undefined}
          onSubmitted={runId => navigate(`/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}`)}
        />
      </section>
    </>
  )
}
