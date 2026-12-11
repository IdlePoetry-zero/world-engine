import type { AutonomyCoverageResult, CallPage, MediaManifest, ModelInfo, Provider, ProviderCredentialStatus, ProviderDraft, RestorePreview, Settings } from './types'
import { get, post, put, request } from './transport'

export const operationsApi = {
  listProviders: () => get<{ items: Provider[] }>('/providers'),
  createProvider: (body: ProviderDraft) => post<Provider>('/providers', body, crypto.randomUUID()),
  updateProvider: (providerId: string, body: ProviderDraft) => put<Provider>(`/providers/${encodeURIComponent(providerId)}`, body),
  getProviderCredential: (providerId: string) => get<ProviderCredentialStatus>(`/providers/${encodeURIComponent(providerId)}/credential`),
  saveProviderCredential: (providerId: string, secret: string) => put<{ configured: true; secret_ref: string }>(`/providers/${encodeURIComponent(providerId)}/credential`, { secret }),
  deleteProviderCredential: (providerId: string) => request<void>(`/providers/${encodeURIComponent(providerId)}/credential`, { method: 'DELETE' }, false),
  probeProvider: (providerId: string) => request<{ status?: string; models?: ModelInfo[]; detail?: string }>(`/providers/${encodeURIComponent(providerId)}/probe`, { method: 'POST', headers: { 'Idempotency-Key': crypto.randomUUID() } }, false),
  listModels: (providerId: string) => get<{ items: ModelInfo[] }>(`/models?provider_id=${encodeURIComponent(providerId)}`),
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
export function confirmRestore(file: File, previewId: string, targetRulesetVersion?: string): Promise<{ data_directory: string; ruleset_version?: string }> {
  return request('/restores', {
    method: 'POST', body: file,
    headers: {
      'Content-Type': 'application/zip',
      'Preview-Id': previewId,
      ...(targetRulesetVersion ? { 'Target-Ruleset-Version': targetRulesetVersion } : {}),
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
