import { Component, lazy, Suspense, type ReactNode } from 'react'
import { HashRouter, Outlet, Route, Routes, useLocation } from 'react-router-dom'

import { WorkspaceLayout } from './WorkspaceLayout'
import { ProjectListPage } from '../features/library/ProjectListPage'
import { ProjectCreatePage } from '../features/library/ProjectCreatePage'
import { ProjectLibraryPage } from '../features/library/ProjectLibraryPage'
const CitationNetworkPage = lazy(() => import('../features/citations/CitationPages').then(module => ({ default: module.CitationNetworkPage })))
const CitationDetailPage = lazy(() => import('../features/citations/CitationPages').then(module => ({ default: module.CitationDetailPage })))
const ReaderPage = lazy(() => import('../features/reader/ReaderPage').then(module => ({ default: module.ReaderPage })))
const ReviewPage = lazy(() => import('../features/workspace/ProjectPages').then(module => ({ default: module.ReviewPage })))
const GraphPage = lazy(() => import('../features/workspace/ProjectPages').then(module => ({ default: module.GraphPage })))
const PlotsPage = lazy(() => import('../features/workspace/ProjectPages').then(module => ({ default: module.PlotsPage })))
const RunListPage = lazy(() => import('../features/runs/RunListPage').then(module => ({ default: module.RunListPage })))
const RunCreatePage = lazy(() => import('../features/runs/RunCreatePage').then(module => ({ default: module.RunCreatePage })))
const RunDetailPage = lazy(() => import('../features/runs/RunDetailPage').then(module => ({ default: module.RunDetailPage })))

class RouteErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <section className="panel panel--error" role="alert">
      <h1>页面暂时无法加载</h1><p>请检查网络后重新加载页面。已提交的任务会保留，可从最近任务找回。</p>
      <button type="button" className="button" onClick={() => window.location.reload()}>重新加载页面</button>
    </section> : this.props.children
  }
}

function RouteContent() {
  const { pathname } = useLocation()
  return <RouteErrorBoundary key={pathname}><Suspense fallback={<section className="panel" role="status" aria-live="polite" aria-busy="true"><p>正在加载页面…</p></section>}><Outlet /></Suspense></RouteErrorBoundary>
}

export function App() {
  return (
    <HashRouter>
      <Routes>
        <Route element={<WorkspaceLayout />}>
          <Route element={<RouteContent />}>
          <Route path="/" element={<ProjectListPage />} />
          <Route path="/projects/new" element={<ProjectCreatePage />} />
          <Route path="/projects/:projectId" element={<ProjectLibraryPage />} />
          <Route path="/projects/:projectId/review" element={<ReviewPage />} />
          <Route path="/projects/:projectId/citations" element={<CitationNetworkPage />} />
          <Route path="/projects/:projectId/citations/:mentionId" element={<CitationDetailPage />} />
          <Route path="/projects/:projectId/graph" element={<GraphPage />} />
          <Route path="/projects/:projectId/plots" element={<PlotsPage />} />
          <Route path="/papers/:paperId" element={<ReaderPage />} />
          <Route path="/projects/:projectId/runs" element={<RunListPage />} />
          <Route path="/projects/:projectId/runs/new" element={<RunCreatePage />} />
          <Route path="/projects/:projectId/runs/:runId" element={<RunDetailPage />} />
          <Route path="/runs/:runId" element={<RunDetailPage />} />
          <Route path="*" element={<NotFound />} />
          </Route>
        </Route>
      </Routes>
    </HashRouter>
  )
}

function NotFound() {
  const location = useLocation()
  return <><h1>未找到页面</h1><p className="hint">{location.pathname}</p></>
}
