/**
 * Thin typed HTTP client.
 *
 * Contract:
 * - every failure is an {@link ApiError} carrying the backend error `code`,
 *   the `request_id` for support, and whether a retry can succeed;
 * - the UI never parses human-readable error strings to decide what to show;
 * - requests are aborted by timeout or by the caller's AbortSignal.
 */

export interface ApiErrorPayload {
  error: {
    code: string
    message: string
    details: Record<string, unknown>
    request_id: string
    retryable: boolean
  }
}

export class ApiError extends Error {
  readonly code: string
  readonly status: number
  readonly requestId: string
  readonly retryable: boolean
  readonly details: Record<string, unknown>

  constructor(init: {
    code: string
    message: string
    status: number
    requestId: string
    retryable: boolean
    details?: Record<string, unknown>
    cause?: unknown
  }) {
    super(init.message, init.cause === undefined ? undefined : { cause: init.cause })
    this.name = 'ApiError'
    this.code = init.code
    this.status = init.status
    this.requestId = init.requestId
    this.retryable = init.retryable
    this.details = init.details ?? {}
  }
}

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/+$/, '')
const DEFAULT_TIMEOUT_MS = 15_000

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  timeoutMs?: number
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const {
    method = 'GET',
    body,
    headers = {},
    signal,
    timeoutMs = DEFAULT_TIMEOUT_MS,
  } = options

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(new DOMException('timeout', 'TimeoutError')), timeoutMs)
  const onExternalAbort = () => controller.abort(signal?.reason)
  signal?.addEventListener('abort', onExternalAbort, { once: true })

  const requestHeaders: Record<string, string> = { Accept: 'application/json', ...headers }
  // Multipart bodies must keep the browser-generated boundary: setting Content-Type or
  // JSON.stringify-ing a FormData silently produces "body.file Field required" (422).
  let payload: BodyInit | undefined
  if (body instanceof FormData) {
    payload = body
  } else if (body !== undefined) {
    requestHeaders['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }

  try {
    const response = await fetch(`${API_BASE_URL}${path}`, {
      method,
      headers: requestHeaders,
      body: payload,
      signal: controller.signal,
      credentials: 'same-origin',
    })

    if (!response.ok) {
      throw await toApiError(response)
    }
    if (response.status === 204) {
      return undefined as T
    }
    return (await response.json()) as T
  } catch (error) {
    if (error instanceof ApiError) {
      throw error
    }
    if (isAbortError(error)) {
      if (signal?.aborted) {
        throw new ApiError({
          code: 'REQUEST_ABORTED',
          message: 'Request was cancelled.',
          status: 0,
          requestId: '-',
          retryable: false,
          cause: error,
        })
      }
      throw new ApiError({
        code: 'REQUEST_TIMEOUT',
        message: `The backend did not answer within ${Math.round(timeoutMs / 1000)}s.`,
        status: 0,
        requestId: '-',
        retryable: true,
        cause: error,
      })
    }
    throw new ApiError({
      code: 'NETWORK_UNREACHABLE',
      message: 'Cannot reach the Paper Assistant API. Is the backend running?',
      status: 0,
      requestId: '-',
      retryable: true,
      cause: error,
    })
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', onExternalAbort)
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  const requestId = response.headers.get('X-Request-ID') ?? '-'
  let body: unknown
  try {
    body = await response.json()
  } catch {
    body = undefined
  }

  if (isApiErrorPayload(body)) {
    const { code, message, details, retryable, request_id: bodyRequestId } = body.error
    return new ApiError({
      code,
      message,
      status: response.status,
      requestId: bodyRequestId || requestId,
      retryable,
      details,
    })
  }

  return new ApiError({
    code: `HTTP_${response.status}`,
    message: `Unexpected response (HTTP ${response.status}).`,
    status: response.status,
    requestId,
    retryable: response.status >= 500,
  })
}

export function isApiErrorPayload(value: unknown): value is ApiErrorPayload {
  if (typeof value !== 'object' || value === null || !('error' in value)) {
    return false
  }
  const error = (value as { error: unknown }).error
  if (typeof error !== 'object' || error === null) {
    return false
  }
  const candidate = error as Record<string, unknown>
  return typeof candidate.code === 'string' && typeof candidate.message === 'string'
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && (error.name === 'AbortError' || error.name === 'TimeoutError')) ||
    (error instanceof Error && error.name === 'AbortError')
  )
}

export function toDisplayError(error: unknown): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  return new ApiError({
    code: 'UNKNOWN_ERROR',
    message: error instanceof Error ? error.message : 'Unknown error.',
    status: 0,
    requestId: '-',
    retryable: true,
    cause: error,
  })
}
