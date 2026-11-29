import { toDisplayError, type ApiError } from '../../api/client'

export function ErrorPanel({
  error,
  onRetry,
  title = '操作失败',
}: {
  error: unknown
  onRetry?: () => void
  title?: string
}) {
  const display: ApiError = toDisplayError(error)
  return (
    <section className="panel panel--error" role="alert">
      <h2>{title}</h2>
      <p>{display.message}</p>
      <p>{display.retryable ? '可以重试此操作。' : '请根据提示调整后再试。'}</p>
      <details className="tech-details"><summary>错误技术详情</summary><dl className="kv">
        <dt>错误码</dt>
        <dd>
          <code>{display.code}</code>
        </dd>
        <dt>请求标识</dt>
        <dd>
          <code>{display.requestId}</code>
        </dd>
      </dl></details>
      {display.retryable && onRetry ? (
        <button type="button" className="button" onClick={onRetry}>
          重试
        </button>
      ) : null}
    </section>
  )
}
