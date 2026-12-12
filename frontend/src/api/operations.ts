import type { AutonomyCoverageResult, CallPage, MediaManifest, ModelInfo, Provider, ProviderCredentialStatus, ProviderDraft, RestorePreview, Settings } from './types'
import { get, post, put, request } from './transport'

export type PhysicalAttempt = {
  attempt_id: string
  request_id: string
  parent_trace?: string | null
  correlation_id?: string | null
  world_id?: string | null
  branch_id?: string | null
  job_id?: string | null
  role_task: string
  provider_id?: string | null
  provider_kind?: string | null
  requested_model?: string | null
  attempt_number?: number
  route_reason?: 'primary' | 'fallback' | 'repair' | string
  started_at?: string | null
  ended_at?: string | null
  status: 'reserved' | 'completed' | 'failed' | 'unknown' | 'not_sent' | string
  possibly_billed?: boolean | null
  usage?: Record<string, number | string | null> | null
  cost?: { state?: 'reported' | 'estimated' | 'unknown' | string; amount?: string | number | null; currency?: string | null } | null
  reservation?: { amount?: string | null; currency?: string | null } | null
  reservation_state?: string | null
  reconciliation_eligibility?: { eligible: boolean; reason?: string | null; message?: string | null }
}
export type PhysicalAttemptPage = { items: PhysicalAttempt[]; next_cursor: string | null; has_more: boolean }
export type RestoreCopyResult = { data_directory: string; duplicate: boolean; original_tick?: string | null; existing_tick?: string | null; ruleset_version?: string }
export type OperationsBudget = { mode: 'unlimited' | 'strict'; amount: string | null; currency: string | null; spent: string | null; reserved: string | null; remaining: string | null; unpriced_unknown_attempts?: number; other_currency_unknown_attempts?: number }

export const operationsApi = {
  listProviders: () => get<{ items: Provider[] }>('/providers'),
  createProvider: (body: ProviderDraft) => post<Provider>('/providers', body, crypto.randomUUID()),
  updateProvider: (providerId: string, body: ProviderDraft) => put<Provider>(`/providers/${encodeURIComponent(providerId)}`, body),
  getProviderCredential: (providerId: string) => get<ProviderCredentialStatus>(`/providers/${encodeURIComponent(providerId)}/credential`),
  saveProviderCredential: (providerId: string, secret: string) => put<{ configured: true; secret_ref: string }>(`/providers/${encodeURIComponent(providerId)}/credential`, { secret }),
  deleteProviderCredential: (providerId: string) => request<void>(`/providers/${encodeURIComponent(providerId)}/credential`, { method: 'DELETE' }, false),
  probeProvider: (providerId: string) => request<{ status?: string; models?: ModelInfo[]; detail?: string }>(`/providers/${encodeURIComponent(providerId)}/probe`, { method: 'POST', headers: { 'Idempotency-Key': crypto.randomUUID() } }, false),
  listModels: (providerId: string) => get<{ items: ModelInfo[] }>(`/models?provider_id=${encodeURIComponent(providerId)}`),
  getBudget: () => get<OperationsBudget>('/operations/budget'),
  reconcileAttempt: (attemptId: string, body: { result: 'billed'; amount: string; currency: string } | { result: 'not_billed' }) => post<PhysicalAttempt>(
    `/operations/attempts/${encodeURIComponent(attemptId)}/reconcile`, body, crypto.randomUUID(),
  ),
  listAttempts: (cursor: string | null = null, limit = 100) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (cursor) params.set('cursor', cursor)
    return get<PhysicalAttemptPage>(`/operations/attempts?${params.toString()}`)
  },
  listCalls: (cursor: string | null = null, limit = 100) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (cursor) params.set('cursor', cursor)
    return get<CallPage>(`/operations/calls?${params.toString()}`)
  },
  getSettings: () => get<Settings>('/settings'),
  updateSettings: (body: Settings) => put<Settings>('/settings', body),
  extensions: () => get<{ items: MediaManifest[] }>('/extensions'),
}

export function previewRestore(file: File): Promise<RestorePreview> {
  return request('/restores/preview', {
    method: 'POST', body: file, headers: { 'Content-Type': 'application/zip' },
  }, false)
}
export function confirmRestore(file: File, previewId: string, targetRulesetVersion?: string, restoreCopyId?: string): Promise<RestoreCopyResult> {
  return request('/restores', {
    method: 'POST', body: file,
    headers: {
      'Content-Type': 'application/zip',
      'Preview-Id': previewId,
      ...(targetRulesetVersion ? { 'Target-Ruleset-Version': targetRulesetVersion } : {}),
      ...(restoreCopyId ? { 'Restore-Copy-Id': restoreCopyId } : {}),
    },
  }, false)
}

export function fetchAutonomyCoverage(
  worldId: string,
  branchId: string,
  after?: string,
  signal?: AbortSignal,
): Promise<AutonomyCoverageResult> {
  const query = new URLSearchParams({ branch_id: branchId })
  if (after !== undefined) query.set('after', after)
  return request<AutonomyCoverageResult>(
    `/worlds/${encodeURIComponent(worldId)}/autonomy-coverage?${query.toString()}`,
    { signal },
  )
}
