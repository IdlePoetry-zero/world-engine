import type { ApiErrorBody, Session } from './types'

type ApiErrorEnvelope = ApiErrorBody & { error?: ApiErrorBody }
export type { ApiErrorEnvelope }

export class ApiError extends Error {
  readonly code?: string
  readonly retryable?: boolean
  readonly field_errors?: ApiErrorBody['field_errors']
  readonly correlation_id?: string
  readonly committed_through_tick?: string
  readonly status: number

  constructor(status: number, body: ApiErrorBody) {
    super(body.message ?? `本地 API 请求失败 (${status})`)
    this.name = 'ApiError'
    this.status = status
    this.code = body.code
    this.retryable = body.retryable
    this.field_errors = body.field_errors
    this.correlation_id = body.correlation_id
    this.committed_through_tick = body.committed_through_tick
  }
}

export const apiBase = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, '') || '/api/v1'

export async function request<T>(path: string, init: RequestInit = {}, retrySafeGet = true): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase()
  const url = `${apiBase}${path}`
  const headers = new Headers(init.headers)
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  headers.set('Accept', 'application/json')
  const response = await fetch(url, { ...init, headers, credentials: 'same-origin' })
  if (response.status === 401 && method === 'GET' && retrySafeGet && !path.startsWith('/session')) {
    await request<Session>('/session', { method: 'GET' }, false)
    return request<T>(path, init, false)
  }
  if (!response.ok) {
    let body: ApiErrorBody = {}
    try {
      const envelope = await response.json() as ApiErrorEnvelope
      body = envelope.error ?? envelope
    } catch { /* retain a readable status error */ }
    throw new ApiError(response.status, body)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export const get = <T,>(path: string) => request<T>(path)
export const post = <T,>(path: string, body: unknown, idempotencyKey?: string) => request<T>(path, {
  method: 'POST', body: JSON.stringify(body), headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
}, false)
export const put = <T,>(path: string, body: unknown) => request<T>(path, { method: 'PUT', body: JSON.stringify(body) }, false)
export const patch = <T,>(path: string, body: unknown) => request<T>(path, { method: 'PATCH', body: JSON.stringify(body) }, false)
