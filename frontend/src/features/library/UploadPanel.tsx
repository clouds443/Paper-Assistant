import { useCallback, useEffect, useRef, useState } from 'react'

import { uploadPaper, type UploadReceipt } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

type UploadPanelProps = {
  projectId: string
  onStart?: () => void
  onUploaded?: (receipt: UploadReceipt) => void
}

export function UploadPanel(props: UploadPanelProps) {
  return <ProjectUpload key={props.projectId} {...props} />
}

function ProjectUpload({ projectId, onStart, onUploaded }: UploadPanelProps) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [dragging, setDragging] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [receipts, setReceipts] = useState<{ name: string; receipt: UploadReceipt }[]>([])
  const [currentFile, setCurrentFile] = useState('')
  const locked = useRef(false)
  const retryFiles = useRef<File[]>([])
  const life = useRef<AbortController | null>(null)
  const callback = useRef(onUploaded)
  callback.current = onUploaded

  useEffect(() => {
    const abort = new AbortController()
    life.current = abort
    return () => abort.abort()
  }, [])

  const upload = useCallback(
    async (files: File[]) => {
      if (!files.length || locked.current) {
        return
      }
      locked.current = true
      onStart?.()
      setBusy(true)
      setError(null)
      retryFiles.current = [...files]
      try {
        for (let index = 0; index < files.length; index++) {
          const file = files[index]
          retryFiles.current = files.slice(index)
          setCurrentFile(file.name)
          const receipt = await uploadPaper(projectId, file, life.current?.signal)
          if (life.current?.signal.aborted) {
            return
          }
          setReceipts((current) => [...current, { name: file.name, receipt }])
          callback.current?.(receipt)
        }
        retryFiles.current = []
        if (inputRef.current) {
          inputRef.current.value = ''
        }
      } catch (caught) {
        if (!life.current?.signal.aborted) {
          setError(caught)
        }
      } finally {
        locked.current = false
        if (!life.current?.signal.aborted) {
          setBusy(false)
        }
      }
    },
    [projectId, onStart],
  )

  return (
    <>
      <div
        className={`dropzone ${dragging ? 'dropzone--active' : ''}`}
        role="button"
        tabIndex={0}
        aria-disabled={busy}
        aria-label="拖拽 PDF 到此处或按回车选择文件"
        onClick={() => {
          if (!locked.current) {
            inputRef.current?.click()
          }
        }}
        onDragOver={(event) => {
          event.preventDefault()
          if (!locked.current) {
            setDragging(true)
          }
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          void upload(Array.from(event.dataTransfer.files))
        }}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault()
            if (!locked.current) {
              inputRef.current?.click()
            }
          }
        }}
      >
        <p role="status">
          {busy ? `上传中：${currentFile}…` : '把 PDF 拖到这里，或按回车选择文件'}
        </p>
        <p className="hint">仅接受 PDF；多个文件依次上传，失败后可重试剩余文件。</p>
        <input
          ref={inputRef}
          aria-label="论文 PDF 文件"
          type="file"
          accept="application/pdf"
          multiple
          hidden
          disabled={busy}
          onClick={(event) => event.stopPropagation()}
          onChange={(event) => void upload(Array.from(event.target.files ?? []))}
        />
      </div>
      {error ? (
        <ErrorPanel error={error} title="上传失败" onRetry={() => void upload(retryFiles.current)} />
      ) : null}
      <ul className="list" aria-live="polite">
        {receipts.map(({ name, receipt }, index) => (
          <li key={`${receipt.ingestion_run_id}-${index}`} className="hint">
            已接收：{name} · 解析任务 {receipt.ingestion_run_id.slice(0, 8)}
            {receipt.duplicate_of_document_version_id ? '（重复文件，复用已有版本）' : ''}
          </li>
        ))}
      </ul>
    </>
  )
}
