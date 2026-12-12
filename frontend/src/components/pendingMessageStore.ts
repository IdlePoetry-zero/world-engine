import type { MessageRequest } from '../api/client'

const STORAGE_PREFIX = 'world-engine.pending-message.v1'
export const PENDING_MESSAGE_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000

type StoredRequest = { saved_at: number; principal_id: string; request: MessageRequest }
export type MessageStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

function browserStorage(): MessageStorage | null {
  try { return typeof window === 'undefined' ? null : window.sessionStorage } catch { return null }
}

function storageKey(principalId: string, worldId: string, branchId: string) {
  return `${STORAGE_PREFIX}:${encodeURIComponent(principalId)}:${encodeURIComponent(worldId)}:${encodeURIComponent(branchId)}`
}

function isMessageRequest(value: unknown): value is MessageRequest {
  if (!value || typeof value !== 'object') return false
  const request = value as Record<string, unknown>
  const profile = request.profile
  return typeof request.request_id === 'string' && Boolean(request.request_id)
    && typeof request.world_id === 'string' && typeof request.branch_id === 'string'
    && typeof request.session_id === 'string' && typeof request.actor_id === 'string'
    && typeof request.expected_state_version === 'string' && typeof request.text === 'string'
    && ['auto', 'ask_gm', 'roleplay', 'action', 'author'].includes(String(request.mode))
    && Boolean(profile && typeof profile === 'object'
      && ['fast', 'balanced', 'patient'].includes(String((profile as Record<string, unknown>).speed))
      && ['standard', 'deep', 'exhaustive'].includes(String((profile as Record<string, unknown>).depth)))
}

/** Keep only the exact in-flight request needed for receipt recovery across route changes and reloads. */
export function savePendingMessage(request: MessageRequest, principalId: string | null, storage: MessageStorage | null = browserStorage(), now = Date.now()) {
  if (!storage || !principalId) return false
  try {
    const stored: StoredRequest = { saved_at: now, principal_id: principalId, request }
    storage.setItem(storageKey(principalId, request.world_id, request.branch_id), JSON.stringify(stored))
    return true
  } catch { return false }
}

export function readPendingMessage(principalId: string | null, worldId: string, branchId: string, actorId: string, sessionId: string,
  storage: MessageStorage | null = browserStorage(), now = Date.now()): MessageRequest | null {
  if (!storage || !principalId) return null
  const key = storageKey(principalId, worldId, branchId)
  try {
    const raw = storage.getItem(key)
    if (!raw) return null
    const value: unknown = JSON.parse(raw)
    if (!value || typeof value !== 'object') throw new Error('invalid pending request')
    const record = value as Partial<StoredRequest>
    if (record.principal_id !== principalId || !Number.isFinite(record.saved_at) || now - Number(record.saved_at) > PENDING_MESSAGE_MAX_AGE_MS
      || Number(record.saved_at) > now + 60_000 || !isMessageRequest(record.request)
      || record.request.world_id !== worldId || record.request.branch_id !== branchId
      || record.request.actor_id !== actorId || record.request.session_id !== sessionId) {
      storage.removeItem(key)
      return null
    }
    return record.request
  } catch {
    try { storage.removeItem(key) } catch { /* best effort cleanup */ }
    return null
  }
}

export function clearPendingMessage(principalId: string | null, worldId: string, branchId: string, requestId?: string,
  storage: MessageStorage | null = browserStorage()) {
  if (!storage || !principalId) return false
  const key = storageKey(principalId, worldId, branchId)
  try {
    if (requestId) {
      const raw = storage.getItem(key)
      if (raw) {
        const value: unknown = JSON.parse(raw)
        if (value && typeof value === 'object' && 'request' in value
          && (value as { request?: { request_id?: unknown } }).request?.request_id !== requestId) return false
      }
    }
    storage.removeItem(key)
    return true
  } catch { return false }
}
