import type { ChallengeRequest, CommandStatus, ContestAction, ContestResult, Conversation, HistoryEvent, JobControlRequest, JobDecision, JobDecisionRequest, JobStatusRecord, LifeArrangementUpdateRequest, LongActionAccepted, LongActionRequest, MediaJobRequest, MessageRequest, MessageResponse, NarrativeRewriteResult, NarrativeRewriteStyle, WorldAdvanceRequest } from './types'
import { apiBase, get, patch, post } from './transport'
import { postMessageStream } from './messageStream'

export const playApi = {
  conversation: (worldId: string, branchId: string) => get<Conversation>(`/worlds/${encodeURIComponent(worldId)}/conversation?branch_id=${encodeURIComponent(branchId)}`),
  rewriteNarrative: (worldId: string, requestId: string, style: NarrativeRewriteStyle) => post<NarrativeRewriteResult>(
    `/worlds/${encodeURIComponent(worldId)}/narratives/${encodeURIComponent(requestId)}/rewrite`, { style },
  ),
  history: (worldId: string, branchId: string, after?: string) => {
    const query = new URLSearchParams({ branch_id: branchId, mode: 'auto' })
    if (after) query.set('after', after)
    return get<{ items: HistoryEvent[]; next_cursor: string | null; mode: 'author' | 'player'; has_source_world_pack?: boolean }>(`/worlds/${encodeURIComponent(worldId)}/history?${query}`)
  },
  sendMessage: (worldId: string, body: MessageRequest) => post<MessageResponse>(`/worlds/${encodeURIComponent(worldId)}/messages`, body, body.request_id),
  streamMessage: (worldId: string, body: MessageRequest, progress: (size: number) => void, appendNarrative?: (text: string) => void, signal?: AbortSignal) =>
    postMessageStream(`${apiBase}/worlds/${encodeURIComponent(worldId)}/messages`, body, progress, appendNarrative, signal),
  performChallenge: (worldId: string, challengeId: string, body: ChallengeRequest, key: string) => post<{ passed: boolean; state_version: string }>(
    `/worlds/${encodeURIComponent(worldId)}/challenges/${encodeURIComponent(challengeId)}/attempt`, body, key,
  ),
  changeContest: (worldId: string, body: { branch_id: string; actor_id: string; expected_state_version: string; action: ContestAction }, key: string) =>
    post<ContestResult & { state_version: string }>(`/worlds/${encodeURIComponent(worldId)}/contests`, body, key),
  command: (commandId: string) => get<CommandStatus>(`/commands/${encodeURIComponent(commandId)}`),
  commandByRequest: (requestId: string) => get<CommandStatus>(`/commands/${encodeURIComponent(requestId)}`),
  startLongAction: (worldId: string, body: LongActionRequest, idempotencyKey: string) => post<LongActionAccepted>(`/worlds/${encodeURIComponent(worldId)}/long-actions`, body, idempotencyKey),
  startWorldAdvance: (worldId: string, body: WorldAdvanceRequest, idempotencyKey: string) => post<LongActionAccepted>(`/worlds/${encodeURIComponent(worldId)}/world-advance`, body, idempotencyKey),
  listJobs: (worldId: string, branchId: string) => get<{ items: JobStatusRecord[] }>(`/worlds/${encodeURIComponent(worldId)}/jobs?branch_id=${encodeURIComponent(branchId)}`),
  jobStatus: (jobId: string) => get<JobStatusRecord>(`/jobs/${encodeURIComponent(jobId)}`),
  controlJob: (jobId: string, action: JobControlRequest['action']) => post<LongActionAccepted>(`/jobs/${encodeURIComponent(jobId)}/control`, { action }, crypto.randomUUID()),
  updateJobArrangement: (jobId: string, body: LifeArrangementUpdateRequest) => patch<JobStatusRecord>(`/jobs/${encodeURIComponent(jobId)}/arrangement`, body),
  jobDecisions: (jobId: string) => get<{ items: JobDecision[] }>(`/jobs/${encodeURIComponent(jobId)}/decision`),
  answerJobDecision: (jobId: string, request_id: JobDecisionRequest['request_id'], option_id: JobDecisionRequest['option_id']) => post<LongActionAccepted>(`/jobs/${encodeURIComponent(jobId)}/decision`, { request_id, option_id }),
  enqueueMediaJob: (worldId: string, branchId: string, body: MediaJobRequest) => post<JobStatusRecord>(
    `/worlds/${encodeURIComponent(worldId)}/branches/${encodeURIComponent(branchId)}/media-jobs`, body,
  ),
  mediaAssetUrl: (worldId: string, branchId: string, contentHash: string, actorId?: string) => {
    const query = actorId ? `?actor_id=${encodeURIComponent(actorId)}` : ''
    return `${apiBase}/worlds/${encodeURIComponent(worldId)}/branches/${encodeURIComponent(branchId)}/media/${encodeURIComponent(contentHash)}${query}`
  },
}
