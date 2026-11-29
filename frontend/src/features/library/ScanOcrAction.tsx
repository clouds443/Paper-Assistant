import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'

import { submitScanOcr } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

export function ScanOcrAction({ projectId, paperId, versionId }: {
  projectId: string
  paperId: string
  versionId: string
}) {
  const attempt = useRef<string | undefined>(undefined)
  const submitting = useRef(false)
  const [pending, setPending] = useState(false)
  const [runId, setRunId] = useState<string>()
  const [error, setError] = useState<unknown>(null)

  async function submit() {
    if (submitting.current || runId) return
    submitting.current = true
    setPending(true)
    setError(null)
    try {
      attempt.current ??= crypto.randomUUID()
      const run = await submitScanOcr(projectId, paperId, versionId, attempt.current)
      setRunId(run.run_id)
    } catch (cause) {
      setError(cause)
    } finally {
      submitting.current = false
      setPending(false)
    }
  }

  return <div>
    <p className="hint">无可提取文本。可使用本地 OCR 生成带文字层的 PDF。</p>
    {runId
      ? <Link className="button" to={`/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}`}>查看识别任务</Link>
      : <button type="button" className="button" disabled={pending} onClick={() => void submit()}>
        {pending ? '正在提交…' : '识别扫描件'}
      </button>}
    {error != null && <ErrorPanel title="提交 OCR 失败" error={error} />}
  </div>
}
