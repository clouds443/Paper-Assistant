import { Link, matchPath, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom'

import { fetchReadiness } from '../api/health'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { listProjects, type ProjectSummary, type ReadyHealthResponse } from '../api/endpoints'
import { fetchProject } from '../api/projects'
import { toDisplayError, type ApiError } from '../api/client'
import { ReaderProjectContext, type ReaderProject } from './ReaderProjectContext'
import { EvidenceProvider } from '../components/EvidenceLink/EvidenceProvider'
import { getRun } from '../api/runs'

import { ProjectBreadcrumb } from '../features/workspace/ProjectBreadcrumb'

const modules = [
  { path: '', label: '项目概览' },
  { path: '/runs', label: '任务中心' },
  { path: '/review', label: '综述与导出' },
  { path: '/citations', label: '引用链' },
  { path: '/plots', label: '数据与图表' },
]
const narrowViewport = '(max-width: 900px)'

export function WorkspaceLayout() {
  const params = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const [navOpen, setNavOpen] = useState(() => !window.matchMedia?.(narrowViewport).matches)
  const navToggle = useRef<HTMLButtonElement>(null)
  const [project, setProject] = useState<ProjectSummary | null>(null)
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [projectListError, setProjectListError] = useState(false)
  const [projectListAttempt, setProjectListAttempt] = useState(0)
  const [theme, setTheme] = useState(() => {
    try {
      const saved = localStorage.getItem('paper-assistant-theme')
      return saved === 'light' || saved === 'dark' ? saved : 'system'
    } catch {
      return 'system'
    }
  })
  const [readerProject, setReaderProject] = useState<ReaderProject | null>(null)
  const { pathname, search } = location
  const readerId = params.paperId
  const rootRunId = params.projectId ? undefined : params.runId
  const projectPage = Boolean(params.projectId || readerId || rootRunId)
  const [runProject, setRunProject] = useState<{ runId: string; projectId: string } | null>(null)
  useEffect(() => {
    setRunProject(null)
    if (!rootRunId) return
    const abort = new AbortController(), id = rootRunId
    void getRun(id, abort.signal).then(detail => {
      if (!abort.signal.aborted && detail.run_id === id) setRunProject({ runId: id, projectId: detail.project_id })
    }).catch(() => {})
    return () => abort.abort()
  }, [rootRunId])
  const projectId = readerId
    ? (readerProject?.paperId === readerId ? readerProject.projectId : undefined)
    : rootRunId ? (runProject?.runId === rootRunId ? runProject.projectId : undefined) : params.projectId

  useEffect(() => {
    if (theme === 'system') delete document.documentElement.dataset.theme
    else document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem('paper-assistant-theme', theme)
    } catch {
      // Preference storage is optional.
    }
  }, [theme])

  useEffect(() => {
    if (!projectPage) return
    const controller = new AbortController()
    setProjectListError(false)
    void listProjects(controller.signal).then(page => {
      if (!controller.signal.aborted) {
        setProjects(page.items ?? [])
      }
    }).catch(() => {
      if (!controller.signal.aborted) setProjectListError(true)
    })
    return () => controller.abort()
  }, [projectPage, projectListAttempt])

  useEffect(() => {
    setProject(null)
    if (!projectId) return
    const controller = new AbortController()
    void fetchProject(projectId, controller.signal).then(value => {
      if (!controller.signal.aborted && value.project_id === projectId) setProject(value)
    }).catch(() => {
      // A failed lookup leaves the project breadcrumb unavailable.
    })
    return () => controller.abort()
  }, [projectId])
  const currentProject = project?.project_id === projectId ? project : null
  const closeNav = () => {
    setNavOpen(false)
    navToggle.current?.focus()
  }
  const projectPath = projectId ? `/projects/${encodeURIComponent(projectId)}` : undefined
  const module = projectPage ? modules.find(item => matchPath('/projects/:projectId' + item.path, pathname)) : undefined
  const creatingRun = Boolean(matchPath('/projects/:projectId/runs/new', pathname))
  const parentPath = params.runId || creatingRun ? '/runs' : params.mentionId ? '/citations' : undefined
  const parent = parentPath ? modules.find(item => item.path === parentPath) : undefined
  const current = readerId ? '论文阅读' : params.runId ? '任务详情' : params.mentionId ? '引用详情'
    : creatingRun ? '发起新任务' : matchPath('/projects/new', pathname) ? '新建项目' : module?.label
    ?? (matchPath('/projects/:projectId/graph', pathname) ? '知识图谱' : '未找到页面')
  const activePath = readerId ? '' : parentPath ?? module?.path
  const main = useRef<HTMLElement>(null)
  const previousPath = useRef(pathname)
  useLayoutEffect(() => {
    if (previousPath.current === pathname) return
    previousPath.current = pathname
    const section = new URLSearchParams(search).get('section')
    if (module?.path === '' && (section === 'upload' || section === 'index')) return
    main.current?.focus()
  }, [pathname, search, module])

  useEffect(() => {
    const media = window.matchMedia?.(narrowViewport)
    const onResize = (event: MediaQueryListEvent) => setNavOpen(!event.matches)
    media?.addEventListener?.('change', onResize)
    return () => media?.removeEventListener?.('change', onResize)
  }, [])

  return (
    <div className="app">
      <header className="app__header">
        <div className="app__brand">
          {projectPath && <button
            ref={navToggle}
            type="button"
            className="button button--ghost workspace__toggle"
            aria-controls="workspace-navigation"
            aria-expanded={navOpen}
            aria-label={navOpen ? '收起导航' : '展开导航'}
            onClick={() => setNavOpen(value => !value)}
          >☰</button>}
          <span className="brand-full">Paper Assistant</span>
          <abbr className="brand-compact" title="Paper Assistant">PA</abbr>
        </div>
        {projectPage && <div className="app__project-toolbar">
          <label className="workspace__switcher">
            <span>切换项目</span>
            <select
              aria-label="切换项目"
              aria-describedby="project-switcher-limit"
              title={currentProject?.name ?? '切换项目'}
              value={projectId ?? ''}
              onChange={event => {
                if (event.target.value) navigate(`/projects/${encodeURIComponent(event.target.value)}`)
              }}
            >
              <option value="">{projectListError ? '项目列表不可用' : '选择项目'}</option>
              {projectId && !projects.some(item => item.project_id === projectId) && (
                <option value={projectId}>{currentProject?.name ?? '当前项目'}</option>
              )}
              {projects.map(item => (
                <option key={item.project_id} value={item.project_id}>{item.name}</option>
              ))}
            </select>
          </label>
          <small id="project-switcher-limit">快捷列表最多显示 100 个项目</small>
          {projectListError && <div role="status" className="project-list-error">
            项目列表暂不可用
            <button type="button" className="button button--tiny" onClick={() => setProjectListAttempt(value => value + 1)}>重试项目列表</button>
          </div>}
        </div>}
        <div className="app__settings">
          <ReadinessBadge />
          <label className="theme-control">
            <span>外观</span>
            <select aria-label="外观" value={theme} onChange={event => setTheme(event.target.value)}>
              <option value="system">跟随系统</option>
              <option value="light">浅色</option>
              <option value="dark">深色</option>
            </select>
          </label>
        </div>
      </header>

      <div className={projectPath && navOpen ? 'workspace' : 'workspace workspace--collapsed'}>
        {projectPath && <nav
          id="workspace-navigation"
          hidden={!navOpen}
          className="workspace__nav"
          aria-label="项目导航"
          onKeyDown={event => {
            if (event.key === 'Escape') {
              event.preventDefault()
              closeNav()
            }
          }}
        >
          <p className="workspace__nav-title">项目导航</p>
          <ul>
            {modules.map(item => (
              <li key={item.path}>
                <Link
                  to={projectPath + item.path}
                  aria-current={item.path === activePath ? (module ? 'page' : 'location') : undefined}
                  className="workspace__link"
                  onClick={() => {
                    if (window.matchMedia?.(narrowViewport).matches) setNavOpen(false)
                  }}
                >{item.label}</Link>
              </li>
            ))}
          </ul>
        </nav>}

        <main ref={main} className="workspace__main" tabIndex={-1}>
          {pathname !== '/' && (
            <ProjectBreadcrumb
              current={current}
              project={currentProject && projectPath && module?.path !== '' ? { label: currentProject.name, to: projectPath } : undefined}
              parent={currentProject && projectPath && parent ? { label: parent.label, to: projectPath + parent.path } : undefined}
            />
          )}
          <ReaderProjectContext.Provider value={setReaderProject}>
            <EvidenceProvider><Outlet /></EvidenceProvider>
          </ReaderProjectContext.Provider>
        </main>
      </div>

      <footer className="app__footer">
        <details className="tech-details">
          <summary>部署与数据详情</summary>
          本地部署：默认只绑定 <code>127.0.0.1</code>，论文与产物保存在本机 <code>data/</code> 目录。
        </details>
      </footer>
    </div>
  )
}

function ReadinessBadge() {
  const [health, setHealth] = useState<ReadyHealthResponse | null>(null)
  const [error, setError] = useState<ApiError | null>(null)

  const check = useCallback(async () => {
    setError(null)
    try {
      setHealth(await fetchReadiness())
    } catch (caught) {
      setHealth(null)
      setError(toDisplayError(caught))
    }
  }, [])

  useEffect(() => {
    void check()
  }, [check])

  return (
    <div className="app__status">
      {error ? (
        <span className="badge badge--error" title={error.code}>
          后端不可用
        </span>
      ) : health ? (
        <span className={`badge badge--${health.status === 'ok' ? 'ok' : 'warn'}`}>
          {health.status === 'ok' ? '全部就绪' : `部分能力不可用（${health.status}）`}
        </span>
      ) : (
        <span className="badge">检查中…</span>
      )}
      <details className="service-details">
        <summary>服务详情</summary>
        <div className="service-details__panel">
          {error && <p>{error.message}</p>}
          {health && (
            <>
              <p>服务状态：{health.status}</p>
              <ul>
                {Object.entries(health.capabilities ?? {}).map(([name, available]) => (
                  <li key={name}>{name}：{available ? '可用' : '暂不可用'}</li>
                ))}
              </ul>
            </>
          )}
          {!health && !error && <p>正在检查服务能力…</p>}
          <button type="button" className="button" onClick={() => void check()}>
            重新检查服务
          </button>
        </div>
      </details>
    </div>
  )
}
