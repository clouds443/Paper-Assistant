import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'

import {
  getProject,
  getRun,
  listPapers,
  type ProjectSummary,
  type RunSummary,
} from '../../api/endpoints'
import { listRuns } from '../../api/runs'
import { toDisplayError } from '../../api/client'
import { buildProjectIndex, getRetrievalStatus, type RetrievalStatus } from '../../api/retrieval'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { RunTimeline } from '../../components/RunTimeline/RunTimeline'
import { UploadPanel } from './UploadPanel'
import { ProjectTextSearch } from './ProjectTextSearch'
import { ScanOcrAction } from './ScanOcrAction'
import { ResearchQuestion } from '../assistant/ResearchQuestion'
import { useCursorCollection } from './useCursorCollection'
import './library.css'

const LABELS: Record<string, string> = {
  uploaded: '已上传',
  parsing: '解析中',
  parsed: '已解析',
  indexing: '索引中',
  ready: '已处理',
  needs_ocr: '需要 OCR',
  partial: '部分解析',
  failed: '解析失败',
  deleted: '已删除',
}
const ACTIVE = new Set(['queued', 'running'])
const RUN_LABELS: Record<string, string> = {
  queued: '已入队',
  running: '执行中',
  succeeded: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
  waiting_input: '等待输入',
}
const INDEX_OPERATION = 'index.build'
const runTimeFormat = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
})

function formatRunTime(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '时间未知' : runTimeFormat.format(date)
}

/** Key the entire project-owned state, including requests, on route changes. */
export function ProjectLibraryPage() {
  const { projectId } = useParams<{ projectId: string }>()
  return projectId ? <ProjectLibrary key={projectId} projectId={projectId} /> : null
}

function ProjectLibrary({ projectId }: { projectId: string }) {
  const fetchPage = useCallback(
    (signal: AbortSignal, cursor?: string) =>
      listPapers(projectId, signal, { cursor, limit: 20 }),
    [projectId],
  )
  const collection = useCursorCollection(fetchPage)
  const [project, setProject] = useState<ProjectSummary | null>(null)
  const [projectError, setProjectError] = useState<unknown>(null)
  const [status, setStatus] = useState<RetrievalStatus | null>(null)
  const [statusError, setStatusError] = useState<unknown>(null)
  const [metadataAttempt, setMetadataAttempt] = useState(0)
  const [statusAttempt, setStatusAttempt] = useState(0)
  const [latestIndexRun, setLatestIndexRun] = useState<RunSummary | null>(null)
  const [indexRunAttempt, setIndexRunAttempt] = useState(0)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [run, setRun] = useState<RunSummary | null>(null)
  const [ingestions, setIngestions] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [indexError, setIndexError] = useState<unknown>(null)
  const lock = useRef(false)
  const controller = useRef<AbortController | null>(null)

  useEffect(() => {
    const life = new AbortController()
    controller.current = life
    return () => life.abort()
  }, [])

  useEffect(() => {
    const abort = new AbortController()
    setProjectError(null)
    void getProject(projectId, abort.signal)
      .then((value) => {
        if (!abort.signal.aborted) {
          setProject(value)
        }
      })
      .catch((error) => {
        if (!abort.signal.aborted) {
          setProjectError(error)
        }
      })
    return () => abort.abort()
  }, [projectId, metadataAttempt])

  useEffect(() => {
    const abort = new AbortController()
    setStatusError(null)
    void getRetrievalStatus(projectId, abort.signal)
      .then((value) => {
        if (!abort.signal.aborted) {
          setStatus(value)
        }
      })
      .catch((error) => {
        if (!abort.signal.aborted) {
          setStatusError(error)
        }
      })
    return () => abort.abort()
  }, [projectId, statusAttempt])

  // The last index build lives in the backend, so the summary survives navigation,
  // reloads and other tabs instead of disappearing with this component.
  useEffect(() => {
    const abort = new AbortController()
    void listRuns(projectId, abort.signal, { limit: 1, operation: INDEX_OPERATION })
      .then((page) => {
        if (!abort.signal.aborted) {
          setLatestIndexRun(page.items?.[0] ?? null)
        }
      })
      .catch(() => {
        if (!abort.signal.aborted) {
          setLatestIndexRun(null)
        }
      })
    return () => abort.abort()
  }, [projectId, indexRunAttempt])

  const [params] = useSearchParams()
  const section = params.get('section')
  const [uploadOpen, setUploadOpen] = useState(false)
  const [uploadStarted, setUploadStarted] = useState(false)
  const uploadHeading = useRef<HTMLHeadingElement>(null)
  const indexHeading = useRef<HTMLHeadingElement>(null)
  const indexDetails = useRef<HTMLDetailsElement>(null)
  const needsUploadFocus = useRef(false)
  const hasPapers = collection.items.length > 0
  const empty = !collection.loading && !collection.error && !hasPapers && !collection.cursor
  const uploadVisible = empty || uploadOpen || uploadStarted

  useEffect(() => {
    needsUploadFocus.current = section === 'upload'
    if (section === 'upload') {
      setUploadOpen(true)
    } else if (section === 'index') {
      if (indexDetails.current) indexDetails.current.open = true
      indexHeading.current?.focus()
    }
  }, [section])

  useEffect(() => {
    if (needsUploadFocus.current && uploadVisible) {
      uploadHeading.current?.focus()
      needsUploadFocus.current = false
    }
  }, [section, uploadVisible])

  const pending = collection.items.some((paper) =>
    paper.versions.some((version) =>
      ['uploaded', 'parsing', 'indexing'].includes(version.status),
    ),
  )
  useEffect(() => {
    if (!pending || collection.loading || collection.error) {
      return
    }
    const timer = setTimeout(() => void collection.refresh(), 2500)
    return () => clearTimeout(timer)
  }, [pending, collection.items, collection.loading, collection.error, collection.refresh])

  const index = async () => {
    if (lock.current || (run && ACTIVE.has(run.status))) {
      return
    }
    lock.current = true
    setBusy(true)
    setIndexError(null)
    try {
      const result = await buildProjectIndex(projectId, controller.current?.signal)
      if (!controller.current?.signal.aborted) {
        setRun(result)
      }
    } catch (error) {
      if (!controller.current?.signal.aborted) {
        setIndexError(error)
      }
    } finally {
      lock.current = false
      if (!controller.current?.signal.aborted) {
        setBusy(false)
      }
    }
  }

  const refreshAfterRun = () => {
    void collection.refresh()
    setStatusAttempt((value) => value + 1)
    setIndexRunAttempt((value) => value + 1)
  }
  const terminalRun = run && !ACTIVE.has(run.status) ? run : null
  const indexSummary = terminalRun ?? latestIndexRun
  const lastIndexSuccess = indexSummary && ['succeeded', 'partial'].includes(indexSummary.status)
    ? indexSummary
    : null
  const parsed = collection.items.some((paper) =>
    paper.versions.some((version) => ['parsed', 'ready', 'partial'].includes(version.status)),
  )
  const matching = collection.items.filter((paper) => {
    const state = paper.versions[0]?.status
    const matchesFilter =
      filter === 'all' ||
      (filter === 'processing'
        ? ['uploaded', 'parsing', 'indexing'].includes(state)
        : ['needs_ocr', 'partial', 'failed'].includes(state))
    return matchesFilter && paper.title.toLocaleLowerCase().includes(query.toLocaleLowerCase())
  })

  return (
    <div className="page library-page">
      <header className="library-header">
        <h1>{project?.name ?? '项目概览'}</h1>
        {project && <p className="muted">{project.research_topic || '未设置研究主题'}</p>}
        {projectError ? (
          <ErrorPanel
            title="加载项目失败"
            error={projectError}
            onRetry={() => setMetadataAttempt((value) => value + 1)}
          />
        ) : !project ? (
          <p role="status">加载项目中…</p>
        ) : null}
      </header>
      {project && <ResearchQuestion project={projectId} papers={collection.items} loadingPapers={collection.loading}
        available={parsed || !!collection.cursor}
        morePapers={collection.cursor ? () => void collection.more() : undefined}/>}
      <section className="panel" aria-labelledby="papers-heading">
        <div className="library-heading">
          <h2 id="papers-heading">{empty ? '还没有论文' : '论文库'}</h2>
          {hasPapers && !uploadStarted && (
            <button
              type="button"
              className="button"
              aria-controls="paper-upload"
              aria-expanded={uploadVisible}
              onClick={() => setUploadOpen(!uploadOpen)}
            >
              上传论文
            </button>
          )}
        </div>
        <section id="paper-upload" className="library-upload" hidden={!uploadVisible}>
          <h3 ref={uploadHeading} tabIndex={-1}>上传论文</h3>
          <UploadPanel
            projectId={projectId}
            onStart={() => setUploadStarted(true)}
            onUploaded={(receipt) => {
              setIngestions((current) => [...new Set([...current, receipt.ingestion_run_id])])
              void collection.refresh()
            }}
          />
        </section>
        {(hasPapers || collection.cursor) && (
          <>
            <div className="library-controls">
              <label>
                搜索已加载论文
                <input
                  className="input"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
              <label>
                处理状态
                <select
                  className="input"
                  value={filter}
                  onChange={(event) => setFilter(event.target.value)}
                >
                  <option value="all">全部</option>
                  <option value="processing">处理中</option>
                  <option value="attention">需处理</option>
                </select>
              </label>
            </div>
            <p className="hint">搜索和筛选范围：已加载的 {collection.items.length} 篇论文。</p>
          </>
        )}
        {collection.error ? (
          <ErrorPanel
            title="加载论文失败"
            error={collection.error}
            onRetry={() => void collection.retry()}
          />
        ) : null}
        {collection.loading ? <p role="status">加载论文中…</p> : null}
        <ul className="paper-list">
          {matching.map((paper) => {
            const latest = paper.versions[0]
            return (
              <li className="paper-row" key={paper.paper_id}>
                <Link title={paper.title} to={`/papers/${paper.paper_id}`}>
                  {paper.title}
                </Link>
                <div className="paper-meta">
                  <span>{paper.year ?? '年份未知'} · {latest?.page_count ?? '未知'} 页</span>
                  <span>{LABELS[latest?.status ?? ''] ?? '未知状态'}</span>
                  <Link
                    className="paper-action"
                    to={`/projects/${encodeURIComponent(projectId)}/runs/new?paper=${encodeURIComponent(paper.paper_id)}`}
                  >
                    发起任务
                  </Link>
                </div>
                {latest?.status === 'needs_ocr' ? (
                  <ScanOcrAction key={latest.document_version_id} projectId={projectId} paperId={paper.paper_id} versionId={latest.document_version_id} />
                ) : null}
                {latest?.status === 'partial' && (
                  <p className="hint">仅部分内容已解析，阅读时请对照原文。</p>
                )}
              </li>
            )
          })}
        </ul>
        {!collection.loading && !collection.error && !empty && !matching.length && (
          <p className="hint">已加载论文中没有匹配结果</p>
        )}
        {collection.cursor ? (
          <button
            className="button"
            disabled={collection.loading}
            onClick={() => void collection.more()}
          >
            加载更多论文
          </button>
        ) : null}
      </section>
      <section className="panel library-index" aria-label="检索索引">
        <div className="library-index-summary">
          <h2 ref={indexHeading} tabIndex={-1}>检索索引</h2>
          {statusError ? null : status ? (
            <p>
              {status.has_index ? '已有项目索引 · ' + status.chunk_count + ' 个文本块' : '尚未建立检索索引'}
              {status.has_index && lastIndexSuccess ? `（最近构建 ${formatRunTime(lastIndexSuccess.updated_at)}）` : ''}
            </p>
          ) : <p role="status">检查索引中…</p>}
          {parsed && !(indexError && toDisplayError(indexError).retryable) && (
            <button
              className="button"
              disabled={busy || !!(run && ACTIVE.has(run.status))}
              onClick={() => void index()}
            >
              {busy ? '提交中…' : run && ACTIVE.has(run.status) ? '索引构建中…' : status?.stale ? '重新构建检索索引' : '构建检索索引'}
            </button>
          )}
        </div>
        {status?.has_index && <ProjectTextSearch key={projectId} projectId={projectId}
          titles={new Map(collection.items.map(paper => [paper.paper_id, paper.title]))} />}
        {status && status.has_index && status.stale ? (
          <p className="hint library-index-warning" role="status">
            有 {status.unindexed_parsed_version_count ?? 1} 篇已解析论文尚未进入索引；上传或解析新论文后需要重新构建检索索引，问答、综述和引用才能覆盖它们。
          </p>
        ) : null}
        {indexSummary ? (
          <p className="hint library-index-task" role="status">
            {lastIndexSuccess ? (
              <>✓ 索引构建完成{status?.has_index ? ` · ${status.chunk_count} 个文本块` : ''} · {formatRunTime(lastIndexSuccess.updated_at)}</>
            ) : indexSummary.status === 'failed' || indexSummary.status === 'cancelled' ? (
              <>⚠ 最近一次索引构建{indexSummary.status === 'failed' ? '失败' : '已取消'}（{formatRunTime(indexSummary.updated_at)}）{indexSummary.error?.message ? `：${indexSummary.error.message}` : ''}</>
            ) : (
              <>索引任务{RUN_LABELS[indexSummary.status] ?? indexSummary.status} · {formatRunTime(indexSummary.updated_at)}</>
            )}
            {' '}
            <Link to={`/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(indexSummary.run_id)}`}>查看本次任务</Link>
          </p>
        ) : null}
        {!parsed && !collection.loading && !collection.error && (
          <p className="hint">
            {collection.cursor ? '可加载更多论文，查找已解析版本。' : empty ? '上传论文并完成解析后即可构建索引。' : '请等待解析完成，或上传带文本的 PDF。'}
          </p>
        )}
        <details ref={indexDetails} className="library-details">
          <summary>范围与技术详情</summary>
          <p className="hint">构建范围：本项目所有已解析版本（包含未加载的论文与历史版本），由服务端确定。</p>
          <p className="hint">文档已解析不代表可检索；当前接口无法确认各论文最新版本的覆盖。</p>
          {status?.embedding_model && !statusError && (
            <p className="hint">嵌入模型：{status.embedding_model} · 索引创建：{status.created_at}</p>
          )}
        </details>
        {statusError ? (
          <ErrorPanel
            title="检查索引失败"
            error={statusError}
            onRetry={() => setStatusAttempt((value) => value + 1)}
          />
        ) : null}
        {indexError ? (
          <ErrorPanel title="提交索引失败" error={indexError} onRetry={() => void index()} />
        ) : null}
        {run && ACTIVE.has(run.status) ? (
          <p role="status">索引任务：{RUN_LABELS[run.status]}</p>
        ) : null}
        {run ? (
          <RunWatcher
            key={run.run_id}
            runId={run.run_id}
            collapseHistory={['succeeded', 'partial'].includes(run.status)}
            onTerminal={(result) => {
              setRun(result)
              setLatestIndexRun(result)
              if (result.status === 'succeeded' || result.status === 'partial') {
                refreshAfterRun()
              }
            }}
          />
        ) : null}
      </section>
      {ingestions.map((id) => (
        <RunWatcher
          key={id}
          runId={id}
          onTerminal={() => {
            setIngestions((current) => current.filter((item) => item !== id))
            refreshAfterRun()
          }}
        />
      ))}
    </div>
  )
}

/** SSE shows progress; GET run confirms terminal state even when the stream disconnects. */
function RunWatcher({
  runId,
  onTerminal,
  collapseHistory = false,
}: {
  runId: string
  onTerminal: (run: RunSummary) => void
  collapseHistory?: boolean
}) {
  const done = useRef(onTerminal)
  done.current = onTerminal
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      try {
        const result = await getRun(runId, abort.signal)
        if (abort.signal.aborted) {
          return
        }
        setError(null)
        if (!ACTIVE.has(result.status)) {
          done.current(result)
          return
        }
        timer = setTimeout(() => void poll(), 1500)
      } catch (caught) {
        if (!abort.signal.aborted) {
          setError(caught)
        }
      }
    }
    void poll()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [runId, attempt])

  return (
    <>
      {error ? (
        <ErrorPanel
          error={error}
          title="读取任务状态失败"
          onRetry={() => {
            setError(null)
            setAttempt((value) => value + 1)
          }}
        />
      ) : null}
      {collapseHistory ? (
        <details className="library-details">
          <summary>查看索引执行历史</summary>
          <RunTimeline runId={runId} />
        </details>
      ) : (
        <RunTimeline runId={runId} />
      )}
    </>
  )
}
