import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiRequest } from '../../api/client'
import { subscribeRun } from '../../api/events'
import { artifactFileUrl } from '../../api/endpoints'
import type { RunController } from './useRunController'

export function OcrPublicationLink({ controller }: { controller: RunController }) {
  const { run, runVerified } = controller
  const runId = runVerified && run?.operation === 'document.ocr' && run.status === 'succeeded' ? run.run_id : null
  const projectId = run?.project_id
  const [link, setLink] = useState<{ runId: string; href: string } | null>(null)

  useEffect(() => {
    if (!projectId || !runId) return
    const controller = new AbortController()
    // Run details opened after completion need durable events, including old runs.
    void subscribeRun(runId, 0, {
      signal: controller.signal,
      onEvent(event) {
        if (event.run_id !== runId || event.event_type !== 'artifact.ready' || event.payload.phase !== 'ocr.source.published') return
        const { manifest_artifact_id: manifestId, pdf_artifact_id: pdfId } = event.payload
        if (typeof manifestId !== 'string' || typeof pdfId !== 'string') return
        void apiRequest<{ paper_id?: string; pdf_artifact_id?: string }>(artifactFileUrl(projectId, manifestId), { signal: controller.signal })
          .then(manifest => {
            if (controller.signal.aborted || typeof manifest.paper_id !== 'string' || !manifest.paper_id || manifest.pdf_artifact_id !== pdfId) return
            const href = `/papers/${encodeURIComponent(manifest.paper_id)}?${new URLSearchParams({ publication: manifestId })}`
            setLink({ runId, href })
          }).catch(() => { if (!controller.signal.aborted) setLink(null) })
      },
    })
    return () => controller.abort()
  }, [projectId, runId])

  return link && link.runId === runId ? <Link className="button" to={link.href}>打开原文（OCR 文字层）</Link> : null
}
