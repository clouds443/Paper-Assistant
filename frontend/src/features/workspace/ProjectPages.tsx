import { lazy, type ReactElement } from 'react'
import { useParams } from 'react-router-dom'

// Genuine dependency boundaries: visiting one workspace page never loads the
// other panels (or any future graph/chart rendering dependencies).
const ReviewPanel = lazy(() => import('../research/ReviewPanel').then(module => ({ default: module.ReviewPanel })))
const GraphPanel = lazy(() => import('../graph/GraphPanel').then(module => ({ default: module.GraphPanel })))
const PlotPanel = lazy(() => import('../plots/PlotPanel').then(module => ({ default: module.PlotPanel })))

/** Workspace pages that used to be buried in the reader's assistant column (D1). */

export function ReviewPage() {
  return (
    <ProjectScoped
      label="综述与导出"
      hint="生成综述并下载 HTML/ZIP，引用与证据都会随导出保留。"
      render={(projectId) => <ReviewPanel projectId={projectId} />}
    />
  )
}

export function GraphPage() {
  return (
    <ProjectScoped
      label="知识图谱"
      hint="从各篇论文的实体与关系构建项目图谱。"
      render={(projectId) => <GraphPanel projectId={projectId} />}
    />
  )
}

export function PlotsPage() {
  return (
    <ProjectScoped
      label="数据与图表"
      hint="上传 CSV 生成图表，并下载 PNG/SVG 与绘图脚本。"
      render={(projectId) => <PlotPanel projectId={projectId} />}
    />
  )
}

function ProjectScoped({
  label,
  hint,
  render,
}: {
  label: string
  hint: string
  render: (projectId: string) => ReactElement
}) {
  const { projectId } = useParams()
  if (!projectId) {
    return <p className="hint">缺少项目 id。</p>
  }
  return (
    <div className="page">
      <h1>{label}</h1>
      <p className="hint">{hint}</p>
      {render(projectId)}
    </div>
  )
}
