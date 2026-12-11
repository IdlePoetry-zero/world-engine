import type { ApiErrorBody, AuthorCharacterCardImport, AuthorCharacterDraft, AuthorCharacterPngImport, AuthorCharacterPreview, AuthorCharacterResult, AuthorEntityPreview, AuthorEntityResult, AuthorKinshipLink, AuthorKinshipResult, AuthorOrganizationDraft, AuthorPlaceDraft, AuthorRevisionPreview, AuthorRevisionResult, InvalidatedLeadershipBallotCancellation, LegacyVacancySettlement, NpcRehearsalReport, NpcRehearsalRequest, NpcReviewDraft, NpcReviewPreview, WorldBookImportRequest, WorldBookImportResult, WorldBookPreview, WorldConstraintsSnapshot, WorldConstraintsUpdateRequest, WorldPackAuthoringDraft, WorldPackAuthoringExportRequest, WorldPackAuthoringPreview } from './types'
import { apiBase, get, post, put, request } from './transport'
import { ApiError } from './transport'
import type { ApiErrorEnvelope } from './transport'

export const authoringApi = {
  worldConstraints: (worldId: string, branchId: string) => get<WorldConstraintsSnapshot>(
    `/worlds/${encodeURIComponent(worldId)}/constraints?branch_id=${encodeURIComponent(branchId)}`,
  ),
  updateWorldConstraints: (worldId: string, branchId: string, body: WorldConstraintsUpdateRequest) => put<WorldConstraintsSnapshot>(
    `/worlds/${encodeURIComponent(worldId)}/constraints?branch_id=${encodeURIComponent(branchId)}`, body,
  ),
  validatePack: (draft: unknown) => post<{ valid: boolean; issues: { path: string; message: string; severity: string }[] }>('/packs/validate', draft, crypto.randomUUID()),
  createInterventionPreview: (worldId: string, patchProposal: unknown) => post<unknown>(`/worlds/${encodeURIComponent(worldId)}/interventions/preview`, { patch_proposal: patchProposal }, crypto.randomUUID()),
  createIntervention: (worldId: string, body: { preview_id: string; expected_version: string }) => post<unknown>(`/worlds/${encodeURIComponent(worldId)}/interventions`, body, crypto.randomUUID()),
  previewAuthorRevision: (worldId: string, body: { branch_id: string; patch_proposal: { entity_id: string; component_name: string; replacement: unknown; reason: string } }) => post<AuthorRevisionPreview>(`/worlds/${encodeURIComponent(worldId)}/interventions/preview`, body),
  commitAuthorRevision: (worldId: string, body: { preview_id: string; expected_version: string }) => post<AuthorRevisionResult>(`/worlds/${encodeURIComponent(worldId)}/interventions`, body),
  previewAuthorCharacter: (worldId: string, body: AuthorCharacterDraft) => post<AuthorCharacterPreview>(`/worlds/${encodeURIComponent(worldId)}/author/characters/preview`, body),
  previewNpcReview: (worldId: string, body: NpcReviewDraft) => post<NpcReviewPreview>(`/worlds/${encodeURIComponent(worldId)}/author/npc-reviews/preview`, body),
  commitNpcReview: (worldId: string, body: { preview_id: string }) => post<AuthorCharacterResult>(`/worlds/${encodeURIComponent(worldId)}/author/npc-reviews/commit`, body),
  rehearseNpc: (worldId: string, body: NpcRehearsalRequest) => post<NpcRehearsalReport>(`/worlds/${encodeURIComponent(worldId)}/author/npc-rehearsals`, body),
  previewAuthorCharacterCard: (worldId: string, body: AuthorCharacterCardImport) => post<AuthorCharacterPreview>(`/worlds/${encodeURIComponent(worldId)}/author/characters/import/preview`, body),
  previewAuthorCharacterPng: (worldId: string, file: Blob, query: AuthorCharacterPngImport) => {
    const params = new URLSearchParams(query)
    return request<AuthorCharacterPreview>(
      `/worlds/${encodeURIComponent(worldId)}/author/characters/import/png/preview?${params}`,
      { method: 'POST', body: file, headers: { 'Content-Type': 'image/png' } },
      false,
    )
  },
  commitAuthorCharacter: (worldId: string, body: { preview_id: string }) => post<AuthorCharacterResult>(`/worlds/${encodeURIComponent(worldId)}/author/characters/commit`, body),
  previewAuthorWorldBook: (worldId: string, body: WorldBookImportRequest) => post<WorldBookPreview>(`/worlds/${encodeURIComponent(worldId)}/author/world-books/preview`, body),
  commitAuthorWorldBook: (worldId: string, body: { preview_id: string; public_keys: string[] }) => post<WorldBookImportResult>(`/worlds/${encodeURIComponent(worldId)}/author/world-books/commit`, body),
  previewAuthorPlace: (worldId: string, body: AuthorPlaceDraft) => post<AuthorEntityPreview>(`/worlds/${encodeURIComponent(worldId)}/author/places/preview`, body),
  commitAuthorPlace: (worldId: string, body: { preview_id: string }) => post<AuthorEntityResult>(`/worlds/${encodeURIComponent(worldId)}/author/places/commit`, body),
  previewAuthorOrganization: (worldId: string, body: AuthorOrganizationDraft) => post<AuthorEntityPreview>(`/worlds/${encodeURIComponent(worldId)}/author/organizations/preview`, body),
  commitAuthorOrganization: (worldId: string, body: { preview_id: string }) => post<AuthorEntityResult>(`/worlds/${encodeURIComponent(worldId)}/author/organizations/commit`, body),
  recordAuthorKinshipLink: (worldId: string, body: {
    branch_id: string
    expected_state_version: string
    parent_id: string
    child_id: string
    relationship: AuthorKinshipLink['relationship']
  }, idempotencyKey: string) => post<AuthorKinshipResult>(`/worlds/${encodeURIComponent(worldId)}/author/kinship-links`, body, idempotencyKey),
  endAuthorKinshipLink: (worldId: string, linkId: string, body: {
    branch_id: string
    expected_state_version: string
    expected_created_tick: string
    expected_relationship?: AuthorKinshipLink['relationship']
  }, idempotencyKey: string) => post<AuthorKinshipResult>(`/worlds/${encodeURIComponent(worldId)}/author/kinship-links/${encodeURIComponent(linkId)}/end`, body, idempotencyKey),
  settleLegacyOccupationVacancies: (worldId: string, branchId: string, body: { command_id: string; expected_state_version: string }) => post<LegacyVacancySettlement>(
    `/worlds/${encodeURIComponent(worldId)}/branches/${encodeURIComponent(branchId)}/author/occupations/settle-legacy-vacancies`, body,
  ),
  cancelInvalidatedLeadershipBallot: (worldId: string, branchId: string, ballotId: string, body: {
    command_id: string
    expected_state_version: string
    expected_ballot_revision: number
  }) => post<InvalidatedLeadershipBallotCancellation>(
    `/worlds/${encodeURIComponent(worldId)}/branches/${encodeURIComponent(branchId)}/author/leadership-ballots/${encodeURIComponent(ballotId)}/cancel-invalidated`, body,
  ),
}

export function previewAuthorWorldPack(body: WorldPackAuthoringDraft): Promise<WorldPackAuthoringPreview> {
  return post<WorldPackAuthoringPreview>('/packs/authoring/preview', body)
}

export async function exportAuthorWorldPack(body: WorldPackAuthoringExportRequest): Promise<Blob> {
  const headers = new Headers({ 'Content-Type': 'application/json', 'Accept': 'application/zip' })
  const response = await fetch(`${apiBase}/packs/authoring/export`, {
    method: 'POST', body: JSON.stringify(body), headers, credentials: 'same-origin',
  })
  if (!response.ok) {
    let error: ApiErrorBody = {}
    try {
      const envelope = await response.json() as ApiErrorEnvelope
      error = envelope.error ?? envelope
    } catch { /* retain a readable status error */ }
    throw new ApiError(response.status, error)
  }
  return response.blob()
}
