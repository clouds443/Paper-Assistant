import { Fragment } from 'react'
import { Link } from 'react-router-dom'

type Crumb = { label: string; to: string }

export function ProjectBreadcrumb({ project, parent, current }: { project?: Crumb; parent?: Crumb; current: string }) {
  return (
    <nav aria-label="面包屑" className="breadcrumb">
      {[{ label: '全部项目', to: '/' }, project, parent].map(link => link && (
        <Fragment key={link.to}>
          <Link to={link.to}>{link.label}</Link>
          <span aria-hidden="true">/</span>
        </Fragment>
      ))}
      <span aria-current="page">{current}</span>
    </nav>
  )
}
