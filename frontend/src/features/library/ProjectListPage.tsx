import { useCallback, useState } from 'react'
import { Link } from 'react-router-dom'

import { listProjects } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { useCursorCollection } from './useCursorCollection'
import './library.css'

const activityFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
})

function ActivityTime({ timestamp }: { timestamp: string | null | undefined }) {
  const date = timestamp ? new Date(timestamp) : null
  return (
    <p className="hint">
      最近活动：{date && !Number.isNaN(date.getTime()) ? (
        <time dateTime={timestamp ?? undefined} title={timestamp ?? undefined}>
          {activityFormat.format(date)}
        </time>
      ) : '时间未知'}
    </p>
  )
}

export function ProjectListPage() {
  const fetchPage = useCallback(
    (signal: AbortSignal, cursor?: string) => listProjects(signal, { cursor, limit: 20, order: 'recent_activity' }),
    [],
  )
  const collection = useCursorCollection(fetchPage)
  const [query, setQuery] = useState('')

  const matching = collection.items.filter((project) =>
    `${project.name} ${project.research_topic ?? ''}`
      .toLocaleLowerCase()
      .includes(query.toLocaleLowerCase()),
  )

  return (
    <div className="page library-page">
      <section className="panel" id="project-library">
        <div className="library-heading">
          <h1 id="project-library-heading" tabIndex={-1}>全部项目</h1>
          <Link className="button button--primary" to="/projects/new">新建项目</Link>
        </div>
        <p className="hint">按项目、论文、任务与产物的最近更新排序；查看不改变顺序。</p>
        <label>
          搜索已加载项目
          <input
            className="input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <p className="hint">
          搜索范围：已加载的 {collection.items.length} 个项目；加载更多可扩大范围。
        </p>
        {collection.error ? (
          <ErrorPanel
            error={collection.error}
            title="加载项目失败"
            onRetry={() => void collection.retry()}
          />
        ) : null}
        <ul className="library-cards">
          {matching.map((project) => (
            <li className="library-card" key={project.project_id}>
              <Link to={`/projects/${project.project_id}`}>{project.name}</Link>
              <p className="muted">{project.research_topic || '未设置研究主题'}</p>
              <ActivityTime timestamp={project.last_activity_at} />
            </li>
          ))}
        </ul>
        {!collection.loading && !collection.error && !matching.length ? (
          <>
            <p className="hint">
              {collection.items.length ? '已加载项目中没有匹配结果' : '还没有项目'}
            </p>
            {!collection.items.length ? (
              <p className="hint">点击右上角“新建项目”创建第一个项目；创建后会自动打开该项目。</p>
            ) : null}
          </>
        ) : null}
        {collection.loading ? <p role="status">加载项目中…</p> : null}
        {collection.cursor ? (
          <button
            className="button"
            disabled={collection.loading}
            onClick={() => void collection.more()}
          >
            加载更多项目
          </button>
        ) : null}
      </section>
    </div>
  )
}
