import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { createProject } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import './library.css'

export function ProjectCreatePage() {
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [topic, setTopic] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const locked = useRef(false)
  const mounted = useRef(true)
  const lastCreate = useRef({ name: '', topic: '' })

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const create = async (retry = false) => {
    const input = retry ? lastCreate.current : { name: name.trim(), topic: topic.trim() }
    if (locked.current || !input.name) {
      return
    }
    locked.current = true
    lastCreate.current = input
    setBusy(true)
    setError(null)
    try {
      const result = await createProject(input.name, input.topic || undefined)
      if (mounted.current) {
        navigate(`/projects/${result.project_id}`)
      }
    } catch (caught) {
      if (mounted.current) {
        setError(caught)
      }
    } finally {
      locked.current = false
      if (mounted.current) {
        setBusy(false)
      }
    }
  }

  return (
    <div className="page library-page">
      <section className="panel library-header">
        <h1>新建项目</h1>
        <p className="hint">给项目起一个名字，可填写研究主题；创建后会自动打开该项目。</p>
        <form
          className="library-controls"
          onSubmit={(event) => {
            event.preventDefault()
            void create()
          }}
        >
          <label>
            新项目名称
            <input
              className="input"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label>
            研究主题（可选）
            <input
              className="input"
              value={topic}
              onChange={(event) => setTopic(event.target.value)}
            />
          </label>
          <button className="button button--primary" disabled={busy || !name.trim()}>
            {busy ? '创建中…' : '创建项目'}
          </button>
        </form>
        {error ? (
          <ErrorPanel error={error} title="创建项目失败" onRetry={() => void create(true)} />
        ) : null}
      </section>
    </div>
  )
}
