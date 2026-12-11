import type { Branch, BranchRequest, ContinueAfterDeathRequest, CreateWorldRequest, Pack, PlayerContinuationOptions, PlayerContinuationResult, RecommendedWorldPack, Session, TemplateUpdatePreview, TemplateUpdateResult, World, WorldPackImportResult, WorldPackPlayerSetup, WorldPackPreview, WorldView } from './types'
import { get, post, request } from './transport'

export const worldsApi = {
  session: () => get<Session>('/session'),
  listWorlds: () => get<{ items: World[] }>('/worlds'),
  listPacks: () => get<{ items: Pack[] }>('/packs'),
  listRecommendedWorldPacks: () => get<{ items: RecommendedWorldPack[] }>('/packs/recommended'),
  importRecommendedWorldPack: (
    recommendationId: string,
    openingId: string,
    playerSetup: WorldPackPlayerSetup | undefined,
    idempotencyKey: string,
  ) => post<WorldPackImportResult>(
    `/packs/recommended/${encodeURIComponent(recommendationId)}/import`,
    { opening_id: openingId, player_setup: playerSetup },
    idempotencyKey,
  ),
  previewWorldPack: (archive: File, signal: AbortSignal) => request<WorldPackPreview>('/packs/import/preview', {
    method: 'POST', body: archive, signal, headers: { 'Content-Type': 'application/zip' },
  }, false),
  importWorldPack: (archive: File, previewDigest: string, idempotencyKey: string, openingId?: string, playerSetup?: WorldPackPlayerSetup, enableLivingWorldV2 = false) => request<WorldPackImportResult>('/packs/import', {
    method: 'POST', body: archive,
    headers: {
      'Content-Type': 'application/zip',
      'X-World-Pack-Sha256': previewDigest,
      'Idempotency-Key': idempotencyKey,
      ...(enableLivingWorldV2 ? { 'X-Enable-Living-World-V2': 'true' } : {}),
      ...(openingId ? { 'X-Story-Opening': openingId } : {}),
      ...(playerSetup ? { 'X-Player-Setup': encodeURIComponent(JSON.stringify(playerSetup)) } : {}),
    },
  }, false),
  createWorld: (body: CreateWorldRequest, idempotencyKey: string = crypto.randomUUID()) => {
    const { enable_living_world_v2, ...draft } = body
    return post<World>('/worlds', enable_living_world_v2 ? { ...draft, enable_living_world_v2: true } : draft, idempotencyKey)
  },
  worldView: (worldId: string, branchId?: string, mode: 'player' | 'author' = 'player') => {
    const query = new URLSearchParams({ mode })
    if (branchId) query.set('branch_id', branchId)
    return get<WorldView>(`/worlds/${encodeURIComponent(worldId)}/view?${query}`)
  },
  listBranches: (worldId: string) => get<{ items: Branch[] }>(`/worlds/${encodeURIComponent(worldId)}/branches`),
  playerContinuationOptions: (worldId: string, branchId: string) => get<PlayerContinuationOptions>(
    `/worlds/${encodeURIComponent(worldId)}/continuation-options?branch_id=${encodeURIComponent(branchId)}`,
  ),
  continueAfterDeath: (worldId: string, body: ContinueAfterDeathRequest, idempotencyKey: string = crypto.randomUUID()) => post<PlayerContinuationResult>(
    `/worlds/${encodeURIComponent(worldId)}/continue-after-death`, body, idempotencyKey,
  ),
  previewTemplateUpdate: (worldId: string, branchId: string, archive: File, signal: AbortSignal) => request<TemplateUpdatePreview>(
    `/worlds/${encodeURIComponent(worldId)}/template-updates/preview?branch_id=${encodeURIComponent(branchId)}`,
    { method: 'POST', body: archive, signal, headers: { 'Content-Type': 'application/zip' } },
    false,
  ),
  applyTemplateUpdate: (worldId: string, body: { preview_id: string; label: string }) => post<TemplateUpdateResult>(
    `/worlds/${encodeURIComponent(worldId)}/template-updates`, body,
  ),
  createBranch: (worldId: string, body: BranchRequest, idempotencyKey: string) => post<Branch>(`/worlds/${encodeURIComponent(worldId)}/branches`, body, idempotencyKey),
}
