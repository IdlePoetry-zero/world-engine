import { clearSceneDraftDialogueTarget, sceneObservationFocusId, type BoundSceneDraft, type PlayDraftState, type SceneDraft } from '../sceneDraft'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import type { DraftControl, JobStatusRecord, NavigationGuidance, SceneCreditAction, SceneRecordAction, SimulationProgress } from '../api/client'
import { NarrativeRewriteText } from '../components/NarrativeRewriteText'
import { narrativeRewriteSource } from '../narrativeRewriteSource'
import { NarrativeText } from '../components/NarrativeText'
import { api, ApiError, type Branch, type CharacterEntity, type Conversation, type ConversationItem, type GameMessage, type MarketOfferQuote, type MessageRequest, type OwnLeadershipBallot, type OwnMembership, type OwnPromise, type OwnSafeConductTreaty, type PlayerContinuationOption, type PlayerContinuationOptions, type SafeConductProposalOption, type Settings, type World, type WorldView } from '../api/client'
import { InlineState, PageEmpty } from '../components/States'
import { Icon } from '../components/Icon'
import { MessageReferences } from '../components/MessageReferences'
import { ChallengesPanel } from '../components/ChallengesPanel'
import { ContestsPanel } from '../components/ContestsPanel'
import { InvestigationJournal } from '../components/InvestigationJournal'
import { InstitutionalCreditPanel } from '../components/InstitutionalCreditPanel'
import { LeadershipBallotsPanel } from '../components/LeadershipBallotsPanel'
import { LongActionPanel, type TravelDraftControls } from '../components/LongActionPanel'
import { OccupationsPanel } from '../components/OccupationsPanel'
import { PlaySceneCard, type PlaySceneStage } from '../components/PlaySceneCard'
import { PlayComposer, type ComposerMode } from '../components/PlayComposer'
import { PlayContextTools } from '../components/PlayContextTools'
import { RenderErrorBoundary } from '../components/RenderErrorBoundary'
import { RelationshipInvitationsPanel } from '../components/RelationshipInvitationsPanel'
import { RelationshipPartnershipsPanel } from '../components/RelationshipPartnershipsPanel'
import { SafeConductPanel } from '../components/SafeConductPanel'
import { ShipmentReliefPanel } from '../components/ShipmentReliefPanel'
import { PrivateGiftsPanel } from '../components/PrivateGiftsPanel'
import { ShipmentsPanel } from '../components/ShipmentsPanel'
import { SimulationProgressCard } from '../components/SimulationProgressCard'
import { WorldConstraintsPanel } from '../components/WorldConstraintsPanel'
import { canRestoreModelDraft, canEditFailedMessage, canRetryFailedMessageFromReceipt, conversationErrorCode, isBranchBusyConflict, MESSAGE_RECEIPT_AUTO_POLL_LIMIT, responseMessageId, shouldAutoScrollConversation, shouldContinueMessageReceiptPolling, upsertGameMessage } from '../components/messageRecovery'
import { clearPendingMessage, readPendingMessage, savePendingMessage } from '../components/pendingMessageStore'
import { explicitlyAddressedPerson } from '../components/recipientTarget'
import { nextStatusPollDelay, STATUS_POLL_BASE_DELAY_MS } from '../components/statusPollTiming'
import type { Notice, Page } from '../App'
import { errorMessage, FOREGROUND_STATUS_POLL_INTERVAL_MS, jobReasonLabel } from '../utils'
import { formatWorldDuration, formatWorldRelativeTick } from '../worldTime'
import { investigationRecordElementId } from '../investigationLinks'

const CombatTrucePanel = lazy(() => import('../components/CombatTrucePanel').then((module) => ({ default: module.CombatTrucePanel })))
const CultivationBreakthroughPanel = lazy(() => import('../components/CultivationBreakthroughPanel').then((module) => ({ default: module.CultivationBreakthroughPanel })))

type Mode = ComposerMode
const CONTINUATION_SEARCH_THRESHOLD = 20
type PlayChatJob = {
  commandId?: string
  requestId?: string
  jobId?: string
  status: string
  worldId: string
  branchId: string
  actorId: string
  refreshLongActionList: boolean
  simulationProgress?: SimulationProgress | null
  windowTimings?: JobStatusRecord['window_timings']
}

export function PlayPage({ principalId, world, view, viewError, branches, branchId, loading, sceneStage, draftState, onDraftStateChange, onSelectWorld, onOpenHistory, onBranchChange, onNotice, onRefresh }: { principalId: string | null; world: World | null; view: WorldView | null; viewError: string | null; branches: Branch[]; branchId: string | null; loading: boolean; sceneStage?: PlaySceneStage; draftState: PlayDraftState; onDraftStateChange: (value: PlayDraftState | ((current: PlayDraftState) => PlayDraftState)) => void; onSelectWorld: () => void; onOpenHistory: () => void; onBranchChange: (id: string) => void; onNotice: (notice: Notice) => void; onRefresh: () => void }) {
  const mode = draftState.mode as Mode
  const input = draftState.text
  const sceneDraft = draftState.sceneDraft
  const setInput = (value: string | ((current: string) => string)) => onDraftStateChange((current) => ({
    ...current, text: typeof value === 'function' ? value(current.text) : value,
  }))
  const setMode = (value: Mode) => onDraftStateChange((current) => ({ ...current, mode: value }))
  const setSceneDraft = (value: BoundSceneDraft | null) => onDraftStateChange((current) => ({ ...current, sceneDraft: value }))
  const [messages, setMessages] = useState<GameMessage[]>([])
  const [conversationLoad, setConversationLoad] = useState<{ key: string; conversation?: Conversation; error?: string } | null>(null)
  const [conversationAttempt, setConversationAttempt] = useState(0)
  const [sendingRequest, setSendingRequest] = useState<MessageRequest | null>(null)
  const [receivedCharacters, setReceivedCharacters] = useState(0)
  const [verifiedNarrative, setVerifiedNarrative] = useState('')
  const sending = sendingRequest !== null
  const [receiptRecovery, setReceiptRecovery] = useState<{ key: string; status: 'polling' | 'stalled' | 'error'; polls: number; error?: string } | null>(null)
  const [receiptAttempt, setReceiptAttempt] = useState(0)
  const [checkingDelivery, setCheckingDelivery] = useState(false)
  const [failedRequest, setFailedRequest] = useState<MessageRequest | null>(null)
  const [safeRetryRequestId, setSafeRetryRequestId] = useState<string | null>(null)
  const [job, setJob] = useState<PlayChatJob | null>(null)
  const [profileLoad, setProfileLoad] = useState<{ key: string; profile?: Pick<Settings, 'speed' | 'depth'>; error?: string } | null>(null)
  const [profileAttempt, setProfileAttempt] = useState(0)
  const [continuationLoad, setContinuationLoad] = useState<{ key: string; status: 'ready' | 'error' | 'hidden'; options?: PlayerContinuationOptions; error?: string } | null>(null)
  const [continuationAttempt, setContinuationAttempt] = useState(0)
  const [selectedContinuation, setSelectedContinuation] = useState<{ key: string; actorId: string } | null>(null)
  const [continuationSubmitting, setContinuationSubmitting] = useState(false)
  const [continuationSubmitState, setContinuationSubmitState] = useState<{ key: string; error: string; failedRequest: { key: string; body: { branch_id: string; previous_player_id: string; new_player_id: string; expected_state_version: string } } } | null>(null)
  const worldId = world?.world_id
  const profileRequestKey = `${worldId ?? ''}:${profileAttempt}`
  const currentProfileLoad = profileLoad?.key === profileRequestKey ? profileLoad : null
  const profile = currentProfileLoad?.profile ?? null
  const profileLoading = currentProfileLoad === null
  const profileError = currentProfileLoad?.error ?? null
  const conversationRequestKey = `${worldId ?? ''}:${branchId ?? ''}:${conversationAttempt}`
  const conversationState = conversationLoad?.key === conversationRequestKey ? conversationLoad : null
  const conversation = conversationState?.conversation ?? null
  const pendingActionDraft = conversation?.action_draft
  const conversationSessionId = conversation?.session_id
  const conversationLoading = Boolean(worldId && branchId && !conversationState)
  const conversationError = conversationState?.error ?? null
  const state = view && (!('mode' in view) || view.mode === 'player') ? view.state : undefined
  const playerId = state?.player_id
  const readOnlyStream = useRef<AbortController | null>(null)
  const sendScopeRevision = useRef(0)
  const composer = useRef<HTMLTextAreaElement>(null)
  const story = useRef<HTMLDivElement>(null)
  const followStory = useRef(true)
  const journeyTools = useRef<HTMLDetailsElement>(null)
  const journeyStatus = useRef<HTMLDivElement>(null)
  const investigationStatus = useRef<HTMLDivElement>(null)
  const travelDraftControls = useRef<TravelDraftControls>(null)
  const traveling = state?.own_active_travel?.status === 'in_transit'
  const chatLongActionJob = job?.refreshLongActionList && job.jobId
    && job.worldId === worldId && job.branchId === branchId && job.actorId === playerId
    ? { jobId: job.jobId, worldId: job.worldId, branchId: job.branchId, actorId: job.actorId }
    : null
  const people = useMemo(() => Object.values(state?.entities ?? {}).filter((entity) => entity.kind === 'character' || entity.kind === 'person') as CharacterEntity[], [state?.entities])
  const arrangementContacts = people.filter((person) => person.id !== playerId && person.status === 'active')
  const shipments = state?.own_shipments ?? []
  const shipmentReliefOptions = state?.shipment_relief_options
  const localWorkPostings = state?.local_work_postings
  const ownWorkAssignments = state?.own_work_assignments
  const rawPromises = state?.own_promises
  const promiseDataAvailable = Array.isArray(rawPromises)
  const promises = promiseDataAvailable ? rawPromises.filter(isOwnPromise) : []
  const rawPrivateGifts = (state as unknown as { own_private_gifts?: unknown } | undefined)?.own_private_gifts
  const relationshipInvitations = state?.own_relationship_invitations
  const ownMeetingReflections = state?.own_meeting_reflections
  const relationshipPartnerships = state?.own_relationship_partnerships
  const partnershipProposalTargetIds = state?.partnership_proposal_target_ids
  const relationshipDisclosureOptions = state?.relationship_disclosure_options
  const ownRelationshipDisclosures = state?.own_relationship_disclosures
  const ownMemberships = state?.own_memberships
  const ownLeadershipBallots = state?.own_leadership_ballots
  const safeConductProposalOptions = state?.safe_conduct_proposal_options
  const ownSafeConductTreaties = state?.own_safe_conduct_treaties
  const combatTruceOptions = state?.combat_truce_options
  const ownCombatTruces = state?.own_combat_truces
  const cultivationBreakthroughOptions = state?.cultivation_breakthrough_options
  const rawMarketOffers = state?.market_offers
  const marketOffers = Array.isArray(rawMarketOffers?.offers) ? rawMarketOffers.offers.filter(isMarketOfferQuote) : []
  const marketCurrency = typeof rawMarketOffers?.currency_resource_id === 'string' ? rawMarketOffers.currency_resource_id : null
  const player = people.find((person) => person.id === playerId)
  const playerDead = player?.status === 'dead'
  const characterCanAct = player?.status === 'active'
  const ownResources = playerId ? Object.entries(state?.resources ?? {}).filter(([, resource]) => resource.owner_id === playerId) : []
  const hasEconomyTools = Boolean((localWorkPostings?.length ?? 0) || (ownWorkAssignments?.length ?? 0)
    || shipments.length || (shipmentReliefOptions?.length ?? 0) || marketOffers.length || ownResources.length)
  const hasRelationshipTools = Boolean((relationshipInvitations?.length ?? 0) || (ownMeetingReflections?.length ?? 0)
    || (relationshipPartnerships?.length ?? 0) || (Array.isArray(rawPrivateGifts) && rawPrivateGifts.length)
    || promises.length || (ownMemberships?.length ?? 0) || (ownLeadershipBallots?.length ?? 0)
    || (safeConductProposalOptions?.length ?? 0) || (ownSafeConductTreaties?.length ?? 0)
    || combatTruceOptions || (ownCombatTruces?.length ?? 0) || state?.institutional_credit || state?.institutional_finance)
  const contextGroupCount = 1 + Number(hasEconomyTools) + Number(hasRelationshipTools)
  const continuationRequestKey = `${worldId ?? ''}:${branchId ?? ''}:${playerId ?? ''}:${continuationAttempt}`
  const continuationState = continuationLoad?.key === continuationRequestKey ? continuationLoad : null
  const continuationOptions = continuationState?.status === 'ready' ? continuationState.options ?? null : null
  const selectedContinuationId = selectedContinuation?.key === continuationRequestKey ? selectedContinuation.actorId : ''
  const continuationSubmitError = continuationSubmitState?.key === continuationRequestKey ? continuationSubmitState.error : null
  const failedContinuationRequest = continuationSubmitState?.key === continuationRequestKey ? continuationSubmitState.failedRequest : null
  const modeForActor = characterCanAct ? mode : 'ask_gm'
  const playerPlaceId = typeof player?.location_id === 'string' ? player.location_id : null
  const scopedFailedRequest = failedRequest && failedRequest.world_id === worldId && failedRequest.branch_id === branchId
    && failedRequest.session_id === conversationSessionId && failedRequest.actor_id === conversation?.actor_id
    ? failedRequest : null
  const recoveredPending = scopedFailedRequest && conversation?.items.some((item) => item.request_id === scopedFailedRequest.request_id && item.status === 'running')
    ? scopedFailedRequest.request_id : undefined
  const receiptRecoveryKey = `${worldId ?? ''}:${branchId ?? ''}:${conversationSessionId ?? ''}:${recoveredPending ?? ''}`
  const awaitingReply = sending || Boolean(recoveredPending) || Boolean(failedRequest)
  const hasUnsentSpeech = modeForActor === 'roleplay' && Boolean(input.trim())
  const departureHeld = awaitingReply || hasUnsentSpeech
  const composerReady = Boolean(branchId && playerId && conversation?.actor_id === playerId && profile && !profileLoading && !conversationLoading && !conversationError && !loading && !viewError && !awaitingReply)
  const canPrepareQuery = composerReady
  const canPrepareAction = canPrepareQuery && characterCanAct
  const canPrepareSceneDraft = modeForActor !== 'author'
  const sceneKey = JSON.stringify([worldId, branchId, playerId, playerPlaceId, state?.own_active_travel?.journey_id])
  const canPlanRoute = Boolean(playerId && characterCanAct && !loading && !viewError && canPrepareSceneDraft && !departureHeld)
  const followupDraftId = sceneDraft?.source.kind === 'followup' ? sceneDraft.source.id : null
  const sceneDraftFollowup = followupDraftId ? state?.scene_followups?.find((entry) => entry.id === followupDraftId) : undefined
  const sceneDraftFollowupPerson = sceneDraftFollowup ? state?.entities[sceneDraftFollowup.person_id] : undefined
  const boundTarget = sceneDraft?.dialogueTargetId
  const boundContact = boundTarget ? state?.entities[boundTarget] : undefined
  const sceneDraftStale = sceneDraft !== null && (sceneDraft.sceneKey !== sceneKey
    || (Boolean(boundTarget) && (traveling || !boundContact || boundContact.status !== 'active'
      || boundContact.location_id !== playerPlaceId || !playerPlaceId
      || !['character', 'person'].includes(boundContact.kind)))
    || (boundTarget !== undefined && sceneDraft.source.kind === 'followup'
      && sceneDraftFollowup?.person_id !== boundTarget)
    || (boundTarget !== undefined && sceneDraft.source.kind === 'continuity'
      && !state?.scene_continuity?.continuing_matters?.some((entry) => entry.id === sceneDraft.source.id
        && entry.people?.some((person) => person.id === boundTarget))
      && !(sceneDraft.source.id === boundTarget
        && state?.scene_continuity?.scene_comparison?.changes?.some((entry) => entry.id === boundTarget)))
    || (sceneDraft.source.kind === 'person'
      ? traveling || state?.entities[sceneDraft.source.id]?.location_id !== playerPlaceId
        || state?.entities[sceneDraft.source.id]?.status !== 'active'
      : sceneDraft.source.kind === 'opportunity'
      ? !state?.scene_opportunities?.some((entry) => entry.opportunity_id === sceneDraft.source.id
        && entry.draft?.mode === sceneDraft.mode)
      : sceneDraft.source.kind === 'followup'
      ? traveling || !sceneDraftFollowup || sceneDraftFollowupPerson?.location_id !== playerPlaceId
        || sceneDraftFollowupPerson?.status !== 'active'
      : sceneDraft.source.kind === 'observation'
      ? !state?.local_ambient_observations?.some((entry) => entry.id === sceneDraft.source.id)
        && !state?.scene_revisit?.observations.some((entry) => entry.id === sceneDraft.source.id)
        && !state?.scene_continuity?.since_return?.some((entry) => entry.id === sceneDraft.source.id)
        && !state?.scene_continuity?.continuing_matters?.some((entry) => entry.id === sceneDraft.source.id && entry.kind === 'local_observation')
      : sceneDraft.source.kind === 'continuity'
      ? state?.scene_continuity?.location_id !== playerPlaceId
        || (!state?.scene_continuity?.continuing_matters?.some((entry) => entry.id === sceneDraft.source.id)
          && !state?.scene_continuity?.scene_comparison?.changes?.some((entry) => entry.id === sceneDraft.source.id))
      : !state?.available_case_anchors?.some((entry) => entry.anchor_id === sceneDraft.source.id
        && !state.case_files?.some((file) => file.case_id === entry.case_id))))

  useLayoutEffect(() => {
    const transcript = story.current
    if (transcript && shouldAutoScrollConversation(messages.length, followStory.current)) transcript.scrollTop = transcript.scrollHeight
  }, [messages.length, sending, conversationSessionId])

  useLayoutEffect(() => {
    return () => { sendScopeRevision.current += 1; readOnlyStream.current?.abort() }
  }, [worldId, branchId, playerId, conversationAttempt, conversationSessionId])

  useEffect(() => {
    let active = true
    // The selected world/branch key keeps old projection data out of the current view.
    if (!worldId || !branchId) return () => { active = false }
    void api.conversation(worldId, branchId)
      .then((result) => {
        if (!active) return
        setConversationLoad({ key: conversationRequestKey, conversation: result })
        setMessages(messagesFromConversation(result.items))
        const storedRequest = readPendingMessage(principalId, worldId, branchId, result.actor_id, result.session_id)
        const storedReceipt = storedRequest && result.items.find((item) => item.request_id === storedRequest.request_id)
        if (storedRequest && (!storedReceipt || storedReceipt.status === 'running' || canRetryFailedMessageFromReceipt(storedReceipt))) {
          setFailedRequest(storedRequest)
          setSafeRetryRequestId(storedReceipt && canRetryFailedMessageFromReceipt(storedReceipt) ? storedRequest.request_id : null)
        } else if (storedRequest) {
          clearPendingMessage(principalId, worldId, branchId, storedRequest.request_id)
          setFailedRequest((current) => current?.request_id === storedRequest.request_id ? null : current)
          setSafeRetryRequestId(null)
        } else {
          setFailedRequest((current) => current?.world_id === worldId && current.branch_id === branchId ? current : null)
        }
        const latest = result.items.filter((item) => item.status === 'succeeded' && item.result?.job_id).at(-1)
        if (latest?.result?.job_id) setJob({ requestId: latest.request_id, jobId: latest.result.job_id, status: 'queued', worldId, branchId, actorId: result.actor_id, refreshLongActionList: true })
      })
      .catch((reason) => { if (active) setConversationLoad({ key: conversationRequestKey, error: errorMessage(reason) }) })
    return () => { active = false }
  }, [worldId, branchId, conversationRequestKey, principalId])

  useEffect(() => {
    if (!recoveredPending || !worldId || !branchId || !conversationSessionId) return
    let active = true
    let timer: number | undefined
    let inFlight = false
    let polls = 0
    let delay = STATUS_POLL_BASE_DELAY_MS
    let lastSnapshot = ''
    const poll = async () => {
      if (!active || inFlight) return
      inFlight = true
      polls += 1
      setReceiptRecovery({ key: receiptRecoveryKey, status: 'polling', polls })
      try {
        let durableReceipt: Awaited<ReturnType<typeof api.commandByRequest>> | null = null
        let status: string | undefined
        try {
          durableReceipt = await api.commandByRequest(recoveredPending)
          status = durableReceipt.status
          const snapshot = JSON.stringify([durableReceipt.status, durableReceipt.result, durableReceipt.error])
          delay = nextStatusPollDelay(delay, snapshot !== lastSnapshot)
          lastSnapshot = snapshot
        } catch (reason) {
          if (!(reason instanceof ApiError && reason.status === 404)) throw reason
        }
        if (!active) return
        const result = await api.conversation(worldId, branchId)
        if (!active) return
        if (result.session_id !== conversationSessionId || result.actor_id !== conversation?.actor_id) {
          setReceiptRecovery({ key: receiptRecoveryKey, status: 'error', polls, error: '会话身份已变化，请重新读取对话记录。' })
          return
        }
        setConversationLoad({ key: conversationRequestKey, conversation: result })
        setMessages(messagesFromConversation(result.items))
        const row = result.items.find((item) => item.request_id === recoveredPending)
        if (row?.status === 'succeeded') {
          clearPendingMessage(principalId, worldId, branchId, recoveredPending)
          setFailedRequest((current) => current?.request_id === recoveredPending ? null : current)
          setSafeRetryRequestId(null)
          setReceiptRecovery(null)
          onRefresh()
          return
        }
        if (row?.status === 'failed') {
          const request = readPendingMessage(principalId, worldId, branchId, result.actor_id, result.session_id)
          if (canRetryFailedMessageFromReceipt(row) && request) {
            setFailedRequest(request)
            setSafeRetryRequestId(recoveredPending)
          } else {
            clearPendingMessage(principalId, worldId, branchId, recoveredPending)
            setFailedRequest((current) => current?.request_id === recoveredPending ? null : current)
            setSafeRetryRequestId(null)
          }
          setReceiptRecovery(null)
          onRefresh()
          return
        }
        if (!row && status === 'succeeded') {
          const commandResult = durableReceipt?.result
          const content = typeof commandResult === 'string' ? commandResult : commandResult?.content
          setMessages((current) => {
            const withPlayer = upsertGameMessage(current, { id: `request-${recoveredPending}`, role: 'player',
              content: readPendingMessage(principalId, worldId, branchId, result.actor_id, result.session_id)?.text ?? '',
              source: 'api', delivery: 'accepted' })
            return content ? upsertGameMessage(withPlayer, { id: responseMessageId(recoveredPending), role: 'gm', content, source: 'api',
              kind: typeof commandResult === 'string' ? undefined : commandResult?.kind,
              worldEffect: typeof commandResult === 'string' ? undefined : commandResult?.world_effect,
              elapsedTicks: typeof commandResult === 'string' ? undefined : commandResult?.elapsed_ticks,
              references: typeof commandResult === 'string' ? undefined : commandResult?.references,
              navigationGuidance: typeof commandResult === 'string' ? undefined : commandResult?.navigation_guidance }) : withPlayer
          })
          clearPendingMessage(principalId, worldId, branchId, recoveredPending)
          setFailedRequest((current) => current?.request_id === recoveredPending ? null : current)
          setSafeRetryRequestId(null); setReceiptRecovery(null); onRefresh()
          return
        }
        if (!row && status === undefined) {
          const storedRequest = readPendingMessage(principalId, worldId, branchId, result.actor_id, result.session_id)
          if (storedRequest?.request_id === recoveredPending) {
            setFailedRequest(storedRequest)
            setSafeRetryRequestId(recoveredPending)
          }
          setReceiptRecovery({ key: receiptRecoveryKey, status: 'stalled', polls })
          return
        }
        if (!row && ['failed', 'cancelled'].includes(status ?? '')) {
          clearPendingMessage(principalId, worldId, branchId, recoveredPending)
          setFailedRequest((current) => current?.request_id === recoveredPending ? null : current)
          setSafeRetryRequestId(null)
          setReceiptRecovery({ key: receiptRecoveryKey, status: 'error', polls, error: durableReceipt?.error?.message ?? '后端确认请求已结束；对话记录尚未同步。' })
          return
        }
        if (row?.status !== 'running' && ['failed', 'cancelled'].includes(status ?? '')) {
          setReceiptRecovery({ key: receiptRecoveryKey, status: 'error', polls, error: '命令已结束但对话记录尚未同步；请手动核对回执。' })
          return
        }
        if (shouldContinueMessageReceiptPolling('running', polls)) {
          timer = window.setTimeout(() => { void poll() }, delay)
        } else {
          setReceiptRecovery({ key: receiptRecoveryKey, status: 'stalled', polls })
        }
      } catch (reason) {
        if (active) setReceiptRecovery({ key: receiptRecoveryKey, status: 'error', polls, error: errorMessage(reason) })
      } finally {
        inFlight = false
      }
    }
    void poll()
    return () => { active = false; if (timer !== undefined) window.clearTimeout(timer) }
  }, [recoveredPending, receiptAttempt, worldId, branchId, principalId, conversationSessionId, conversation?.actor_id, conversationRequestKey, receiptRecoveryKey, onRefresh])

  useEffect(() => {
    if (!worldId || !branchId || !playerId || !playerDead) {
      return
    }
    let active = true
    const key = continuationRequestKey
    void api.playerContinuationOptions(worldId, branchId)
      .then((options) => {
        if (active) setContinuationLoad({ key, status: 'ready', options })
      })
      .catch((reason) => {
        if (!active) return
        if (reason instanceof ApiError && (reason.status === 403 || reason.status === 404)) {
          // The endpoint is owner-scoped. Hide continuation controls for other
          // accounts rather than exposing a prompt based on the dead actor.
          setContinuationLoad({ key, status: 'hidden' })
        } else {
          setContinuationLoad({ key, status: 'error', error: errorMessage(reason) })
        }
      })
    return () => { active = false }
  }, [worldId, branchId, playerId, playerDead, continuationRequestKey])

  useEffect(() => {
    let active = true
    const key = profileRequestKey
    void api.getSettings().then((settings) => {
      if (active) setProfileLoad({ key, profile: { speed: settings.speed, depth: settings.depth } })
    }).catch((reason) => {
      if (active) setProfileLoad({ key, error: errorMessage(reason) })
    })
    return () => { active = false }
  }, [profileRequestKey])
  useEffect(() => {
    if (job?.jobId || !job?.commandId || !['queued', 'running', 'waiting_input'].includes(job.status)) return
    const commandId = job.commandId
    let active = true
    let inFlight = false
    const timer = window.setInterval(() => {
      if (inFlight) return
      inFlight = true
      void api.command(commandId).then((result) => {
        if (!active) return
        setJob((current) => current ? { ...current, status: result.status } : current)
        const commandResult = result.result
        if (result.status === 'succeeded' && commandResult) {
          const content = typeof commandResult === 'string' ? commandResult : commandResult.content
          if (content) setMessages((current) => upsertGameMessage(current, {
            id: job.requestId ? responseMessageId(job.requestId) : `cmd-${commandId}`, role: 'gm', content, source: 'api',
            kind: typeof commandResult === 'string' ? undefined : commandResult.kind,
            worldEffect: typeof commandResult === 'string' ? undefined : commandResult.world_effect,
            elapsedTicks: typeof commandResult === 'string' ? undefined : commandResult.elapsed_ticks,
            references: typeof commandResult === 'string' ? undefined : commandResult.references,
            navigationGuidance: typeof commandResult === 'string' ? undefined : commandResult.navigation_guidance,
          }))
          if (result.committed_through_tick) { onNotice({ kind: 'success', text: `行动已完成 · 世界时间 ${result.committed_through_tick}` }); onRefresh() }
        }
        if (['failed', 'cancelled'].includes(result.status)) onNotice({ kind: 'error', text: result.error?.message ?? `任务${result.status === 'failed' ? '失败' : '已取消'}` })
      }).catch((reason) => { if (active) { setJob((current) => current ? { ...current, status: 'unavailable' } : current); onNotice({ kind: 'error', text: errorMessage(reason) }) } })
        .finally(() => { inFlight = false })
    }, FOREGROUND_STATUS_POLL_INTERVAL_MS)
    return () => { active = false; window.clearInterval(timer) }
  }, [job?.commandId, job?.jobId, job?.requestId, job?.status, onNotice, onRefresh])


  const handleChatJobStatus = useCallback((result: JobStatusRecord) => {
    setJob((current) => current?.jobId === result.job_id
      ? { ...current, status: result.status, simulationProgress: result.simulation_progress ?? current.simulationProgress, windowTimings: result.window_timings ?? current.windowTimings }
      : current)
    if (['paused', 'waiting_input', 'succeeded', 'failed', 'cancelled'].includes(result.status)) {
      const readback = describeLongAction(result, view?.state.calendar?.day_seconds, view?.state.calendar?.year_days)
      setMessages((current) => upsertGameMessage(current, {
        id: `job-${result.job_id}-readback`, role: 'system', content: readback, source: 'api', jobId: result.job_id,
      }))
    }
    if (result.status === 'succeeded') {
      onNotice({ kind: 'success', text: '后台行动已结束' })
    } else if (['failed', 'cancelled', 'paused'].includes(result.status)) {
      onNotice({ kind: 'error', text: result.reason_code ? jobReasonLabel(result.reason_code) : jobStatusLabel(result.status) })
    }
    if (['paused', 'waiting_input', 'succeeded', 'failed', 'cancelled'].includes(result.status)) onRefresh()
  }, [onNotice, onRefresh, view?.state.calendar?.day_seconds, view?.state.calendar?.year_days])

  const executeRequest = async (request: MessageRequest, retry = false) => {
    const sendScope = sendScopeRevision.current
    savePendingMessage(request, principalId)
    const controller = request.mode === 'ask_gm' ? new AbortController() : null
    readOnlyStream.current = controller
    setSendingRequest(request)
    setReceivedCharacters(0)
    setVerifiedNarrative('')
    try {
      const result = await api.streamMessage(request.world_id, request, size => {
        if (sendScope === sendScopeRevision.current) setReceivedCharacters(size)
      }, text => {
        if (sendScope === sendScopeRevision.current) setVerifiedNarrative(current => current + text)
      }, controller?.signal)
      if (sendScope !== sendScopeRevision.current) return
      if (result.action_draft || result.closed_draft_id) {
        setConversationLoad((current) => {
          if (current?.key !== conversationRequestKey || !current.conversation) return current
          return { ...current, conversation: { ...current.conversation, action_draft: result.action_draft } }
        })
      }
      let rewriteSource = narrativeRewriteSource(request.request_id, result.kind)
      if (retry && result.content && rewriteSource) {
        // A receipt recovered on retry can succeed even if its conversation row never completed.
        const persisted = await api.conversation(request.world_id, request.branch_id).catch(() => null)
        if (sendScope !== sendScopeRevision.current) return
        const item = persisted?.session_id === request.session_id && persisted.actor_id === request.actor_id
          ? persisted.items.find((entry) => entry.request_id === request.request_id)
          : undefined
        rewriteSource = item?.status === 'succeeded' && item.result?.content === result.content
          ? narrativeRewriteSource(item.request_id, item.result.kind, item.result.rewrites)
          : undefined
      }
      setMessages((current) => current.map((message) => message.id === `request-${request.request_id}` ? { ...message, delivery: 'accepted' } : message))
      setMessages((current) => result.content ? upsertGameMessage(current, {
        id: responseMessageId(request.request_id), role: 'gm', content: result.content, source: 'api', kind: result.kind,
        worldEffect: result.world_effect, elapsedTicks: result.elapsed_ticks, references: result.references, rewriteSource,
        navigationGuidance: result.navigation_guidance,
      }) : current)
      if (result.job_id || result.command_id) {
        setJob({
          commandId: result.command_id,
          requestId: request.request_id,
          jobId: result.job_id,
          status: 'queued',
          worldId: request.world_id,
          branchId: request.branch_id,
          actorId: request.actor_id,
          refreshLongActionList: Boolean(result.job_id && result.kind === 'action' && result.world_effect === false),
        })
        if (!result.content) setMessages((current) => current.some((message) => message.id === `pending-${result.message_id}`) ? current : [...current, { id: `pending-${result.message_id}`, role: 'system', content: '请求已提交，等待本地引擎处理。', source: 'api' }])
      }
      clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
      setFailedRequest(null)
      setSafeRetryRequestId(null)
      if (result.world_effect) onRefresh()
    } catch (reason) {
      if (sendScope !== sendScopeRevision.current) return
      if (controller?.signal.aborted) {
        setFailedRequest(request)
        setSafeRetryRequestId(null)
        onNotice({ kind: 'info', text: '已停止等待，可以用原请求核对回执。' })
        return
      }
      const invalidDialogueReply = reason instanceof ApiError && reason.code === 'INVALID_DIALOGUE_REPLY'
      const branchBusy = isBranchBusyConflict(reason)
      if (canRestoreModelDraft(reason)) {
        clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
        setFailedRequest(null)
        setSafeRetryRequestId(null)
        setInput((current) => current || request.text)
      } else {
        const uncertain = !(reason instanceof ApiError) || reason.retryable || reason.code === 'REQUEST_IN_PROGRESS' || reason.status >= 500
        if (branchBusy || !uncertain) clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
        setFailedRequest(branchBusy || !uncertain ? null : request)
        setSafeRetryRequestId(null)
      }
      const content = invalidDialogueReply ? `${errorMessage(reason)} 模型调用可能产生费用。` : errorMessage(reason)
      setMessages((current) => [...current.filter((message) => message.id !== `error-${request.request_id}`), { id: `error-${request.request_id}`, role: 'error', content, source: 'api', errorCode: reason instanceof ApiError ? reason.code : undefined }])
      setMessages((current) => current.map((message) => message.id === `request-${request.request_id}` ? { ...message, delivery: 'failed' } : message))
    } finally {
      if (readOnlyStream.current === controller) readOnlyStream.current = null
      setSendingRequest((current) => current?.request_id === request.request_id ? null : current)
    }
  }
  const send = (draft?: DraftControl, scene?:
    { text: string; mode: 'ask_gm'; scene_observation: true } |
    { text: string; mode: 'action'; case_anchor_id: string } |
    { text: string; mode: 'action'; scene_action: SceneCreditAction | SceneRecordAction },
  ) => {
    const close = draft?.operation === 'confirm' || draft?.operation === 'cancel'
    if (!world || !branchId || !conversation || !profile || !composerReady) return
    if (scene && (!canPrepareSceneDraft || input.trim() || (scene.mode === 'action' && !characterCanAct))) return
    if (!scene && !close && (!input.trim() || sceneDraftStale)) return
    const text = scene?.text ?? (close ? (draft.operation === 'confirm' ? '确认执行这份草稿。' : '取消这份草稿。') : input.trim())
    const observationFocusId = scene || draft ? undefined : sceneObservationFocusId(sceneDraft?.source ?? null, sceneDraft?.text ?? '', input, modeForActor)
    const selectedPersonId = sceneDraft?.dialogueTargetCleared
      ? null
      : sceneDraft?.dialogueTargetId ?? (sceneDraft?.source.kind === 'person' ? sceneDraft.source.id : null)
    const selectedPerson = selectedPersonId ? arrangementContacts.find((person) => person.id === selectedPersonId) : undefined
    const selectedContext = modeForActor === 'roleplay' ? sceneDraft?.dialogueContext : undefined
    const explicitRecipient = modeForActor === 'roleplay'
      ? explicitlyAddressedPerson(text, arrangementContacts, selectedPersonId ?? playerId ?? '')
      : null
    const sameSelectedName = Boolean(explicitRecipient && selectedPerson?.name && explicitRecipient.name === selectedPerson.name)
    if (selectedContext && selectedPersonId && explicitRecipient && explicitRecipient.id !== selectedPersonId && !sameSelectedName) {
      onNotice({ kind: 'info', text: '这份追问仍绑定原线索中的人物。若要改问其他人，请从其人物卡重新准备对话。' })
      return
    }
    if (explicitRecipient && explicitRecipient.id !== selectedPersonId && !sameSelectedName
      && !window.confirm(`这段角色对白将直接发给「${explicitRecipient.name}」。确认发送给这位角色？`)) return
    const dialogueTargetId = modeForActor === 'roleplay' && !sceneDraft?.dialogueTargetCleared
      ? (sameSelectedName ? selectedPersonId : explicitRecipient?.id ?? selectedPersonId) : undefined
    const request: MessageRequest = {
      request_id: crypto.randomUUID(), world_id: world.world_id, branch_id: branchId,
      session_id: conversation.session_id, actor_id: conversation.actor_id,
      expected_state_version: view?.branch.state_version ?? world.state_version,
      mode: draft ? 'action' : modeForActor, text, profile, draft, ...scene,
      ...(dialogueTargetId && !draft && !scene ? { dialogue_target_id: dialogueTargetId } : {}),
      ...(dialogueTargetId && selectedContext && !draft && !scene ? {
        dialogue_context_kind: selectedContext.kind,
        dialogue_context_id: selectedContext.id,
      } : {}),
      ...(modeForActor === 'roleplay' && sceneDraft?.dialogueTargetCleared && !draft && !scene
        ? { dialogue_target_cleared: true as const } : {}),
      ...(observationFocusId ? { scene_observation: { focus_id: observationFocusId } } : {}),
    }
    setMessages((current) => upsertGameMessage(current, { id: `request-${request.request_id}`, role: 'player', content: text, source: 'local', delivery: 'pending' }))
    if (!close) {
      setInput('')
      setSceneDraft(null)
    }
    void executeRequest(request)
    if (scene) story.current?.scrollIntoView({ block: 'start' })
  }
  const openCase = (id: string, title: string) => send(undefined, {
    mode: 'action', text: `为「${title}」建立私人案卷。`, case_anchor_id: id,
  })
  const submitContinuation = async (request: NonNullable<typeof failedContinuationRequest> | null = null) => {
    if (!worldId || !playerId || !branchId || !continuationOptions || !playerDead || continuationSubmitting) return
    const selected = continuationOptions.items.find((item) => item.actor_id === selectedContinuationId)
    if (!selected) return
    const submission = request ?? {
      key: crypto.randomUUID(),
      body: {
        branch_id: branchId,
        previous_player_id: continuationOptions.previous_player_id,
        new_player_id: selected.actor_id,
        expected_state_version: continuationOptions.state_version,
      },
    }
    setContinuationSubmitting(true)
    setContinuationSubmitState({ key: continuationRequestKey, error: '', failedRequest: submission })
    try {
      const result = await api.continueAfterDeath(worldId, submission.body, submission.key)
      if (result.branch_id !== branchId || result.player_id !== selected.actor_id) {
        throw new Error('服务器返回的分支或角色与本次选择不一致。')
      }
      setContinuationLoad({ key: continuationRequestKey, status: 'hidden' })
      setContinuationSubmitState(null)
      setSelectedContinuation(null)
      setInput('')
      setSceneDraft(null)
      setMode('ask_gm')
      setConversationAttempt((attempt) => attempt + 1)
      onNotice({ kind: 'success', text: `已切换为「${selected.name}」继续当前分支。` })
      onRefresh()
    } catch (reason) {
      setContinuationSubmitState({
        key: continuationRequestKey,
        error: errorMessage(reason),
        failedRequest: submission,
      })
    } finally {
      setContinuationSubmitting(false)
    }
  }
  const checkDelivery = async () => {
    const request = failedRequest
    if (!request || checkingDelivery || sending) return
    const scope = sendScopeRevision.current
    setCheckingDelivery(true)
    setSafeRetryRequestId(null)
    try {
      let durable: Awaited<ReturnType<typeof api.commandByRequest>> | null = null
      try { durable = await api.commandByRequest(request.request_id) }
      catch (reason) { if (!(reason instanceof ApiError && reason.status === 404)) throw reason }
      const result = await api.conversation(request.world_id, request.branch_id)
      if (scope !== sendScopeRevision.current || result.session_id !== request.session_id || result.actor_id !== request.actor_id) return
      const row = result.items.find((item) => item.request_id === request.request_id)
      setConversationLoad({ key: conversationRequestKey, conversation: result })
      setMessages(messagesFromConversation(result.items))
      if (row?.status === 'succeeded') {
        clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
        setFailedRequest(null); setSafeRetryRequestId(null)
        onNotice({ kind: 'success', text: '这条消息已收到并完成。' }); onRefresh()
      } else if (row?.status === 'running') {
        setFailedRequest(request); setSafeRetryRequestId(null)
        onNotice({ kind: 'info', text: '后端仍在处理这条消息；请等待完成后再继续。' })
      } else if (row?.status === 'failed') {
        if (canRetryFailedMessageFromReceipt(row)) {
          setFailedRequest(request); setSafeRetryRequestId(request.request_id)
          onNotice({ kind: 'info', text: '回执确认这条请求可恢复；重试会继续使用同一请求编号。' })
        } else {
          clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
          setFailedRequest(null); setSafeRetryRequestId(null)
          onNotice({ kind: 'error', text: row.result?.message ?? '后端确认这条请求已失败。' })
        }
      } else if (!durable) {
        setFailedRequest(request); setSafeRetryRequestId(request.request_id)
        onNotice({ kind: 'info', text: '没有找到已接收的请求回执；可以用同一请求编号安全重试。' })
      } else if (['failed', 'cancelled'].includes(durable.status)) {
        clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
        setFailedRequest(null); setSafeRetryRequestId(null)
        onNotice({ kind: 'error', text: durable.error?.message ?? '后端确认请求已结束；不会再次发送。' })
      } else {
        setFailedRequest(request); setSafeRetryRequestId(null)
        onNotice({ kind: 'info', text: '后端已接收请求，仍在处理。' })
      }
      if (!row && durable?.status === 'succeeded' && durable.result) {
        const commandResult = durable.result
        const content = typeof commandResult === 'string' ? commandResult : commandResult.content
        if (content) setMessages((current) => upsertGameMessage(upsertGameMessage(current, {
          id: `request-${request.request_id}`, role: 'player', content: request.text, source: 'api', delivery: 'accepted',
        }), {
          id: responseMessageId(request.request_id), role: 'gm', content, source: 'api',
          kind: typeof commandResult === 'string' ? undefined : commandResult.kind,
          worldEffect: typeof commandResult === 'string' ? undefined : commandResult.world_effect,
          elapsedTicks: typeof commandResult === 'string' ? undefined : commandResult.elapsed_ticks,
          references: typeof commandResult === 'string' ? undefined : commandResult.references,
          navigationGuidance: typeof commandResult === 'string' ? undefined : commandResult.navigation_guidance,
        }))
        clearPendingMessage(principalId, request.world_id, request.branch_id, request.request_id)
        setFailedRequest(null); setSafeRetryRequestId(null)
      }
    } catch (reason) {
      if (scope === sendScopeRevision.current) onNotice({ kind: 'error', text: errorMessage(reason) })
    } finally {
      setCheckingDelivery(false)
    }
  }
  const retryFailedRequest = () => {
    if (failedRequest && !sending && safeRetryRequestId === failedRequest.request_id) void executeRequest(failedRequest, true)
  }
  const prepareDraft = (draft: SceneDraft) => {
    const { text, mode: draftMode, source } = draft
    if (draftMode === 'ask_gm' ? !canPrepareQuery : !canPrepareAction) return
    setMode(draftMode)
    const trimmedCurrent = input.trim()
    const trimmedNext = text.trim()
    const preservingUserText = Boolean(trimmedCurrent && sceneDraft === null && trimmedCurrent !== trimmedNext)
    const preparedText = !trimmedCurrent || sceneDraft !== null || trimmedCurrent === trimmedNext
      ? text
      : `${input.trimEnd()}\n${text}`
    if (preparedText === text) {
      setInput(text)
    } else {
      setInput(preparedText)
      onNotice({ kind: 'info', text: '已保留你输入的内容，并在末尾补充了新的操作草稿。' })
    }
    const boundSource = source?.kind === 'observation' && preservingUserText ? undefined : source
    setSceneDraft(boundSource ? { ...draft, source: boundSource, sceneKey, mode: draftMode, text: preparedText } : null)
    composer.current?.focus()
  }
  const prepareActionDraft = (text: string, action?: SceneRecordAction) => action
    ? send({ operation: 'prepare' }, { text, mode: 'action', scene_action: action })
    : prepareDraft({ mode: 'action', text })
  const prepareGmQueryDraft = (text: string) => prepareDraft({ mode: 'ask_gm', text })
  const openSceneTool = (status: HTMLElement | null | undefined) => {
    const tools = journeyTools.current
    if (!tools || !status) return
    tools.open = true
    status.focus({ preventScroll: true })
    status.scrollIntoView({ block: 'start' })
  }
  const openJourneyStatus = () => openSceneTool(journeyStatus.current)
  const openInvestigation = () => openSceneTool(investigationStatus.current)
  const linkInvestigation = (id: string) => {
    const record = document.getElementById(investigationRecordElementId(id))
    if (record) {
      for (let parent = record.parentElement; parent; parent = parent.parentElement) {
        if (parent instanceof HTMLDetailsElement) parent.open = true
      }
    }
    openSceneTool(record ?? investigationStatus.current)
  }
  const planRoute = (routeId: string) => {
    if (!travelDraftControls.current?.prepareRoute(routeId)) {
      onNotice({ kind: 'info', text: '暂时无法准备这条路线。请先处理已有的行程，或刷新查看可走的路线。' })
      return
    }
    openSceneTool(journeyStatus.current?.querySelector<HTMLElement>('#long-action-controls'))
  }
  const prepareGuidancePerson = (guidance: Extract<NavigationGuidance, { kind: 'person' }>) => {
    const person = people.find((entry) => entry.id === guidance.person_id)
    if (person?.status === 'active' && person.location_id === playerPlaceId) {
      prepareDraft({
        mode: 'roleplay', text: `向「${guidance.person_name}」询问路线或当前状况。`,
        source: { kind: 'person', id: guidance.person_id }, dialogueTargetId: guidance.person_id,
      })
    } else {
      prepareGmQueryDraft(`如何在当前分支中找到「${guidance.person_name}」？请区分已确认路线和未知信息。`)
    }
  }
  const onInputKey = (event: KeyboardEvent<HTMLTextAreaElement>) => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send() } }

  if (!world) return <PageEmpty eyebrow="进入世界" title="先选择一个世界。" body="从世界库打开现有存档，或创建一个新的世界。当前没有可展示的虚构进度。" action={<button className="button button-primary" onClick={onSelectWorld}>前往世界库 <Icon name="arrow-right" size={16} /></button>} />
  const clock = view?.branch.current_tick ?? world.current_tick
  const clockTick = /^-?\d+$/.test(clock) ? BigInt(clock) : null
  const calendar = view?.state.calendar
  return <section className="play-page scene-play page-enter">
    <div className="play-topline">
      <h1>{world.title}</h1>
      <div className="play-header-actions">
        <select aria-label="当前分支" className="branch-select" value={branchId ?? ''} onChange={(event) => onBranchChange(event.target.value)} disabled={!branches.length}>
          {branches.length === 0 ? <option value="">尚无分支</option> : branches.map((branch) => <option key={branch.branch_id} value={branch.branch_id}>{branch.label || branch.branch_id.slice(0, 8)}</option>)}
        </select>
        <button type="button" className="button button-secondary button-small" onClick={onOpenHistory}><Icon name="timeline" size={15} />历史</button>
      </div>
    </div>
    <div className="play-statusbar">
      <span className="statusbar-dot" /><span>本地世界</span><span className="status-divider" />
      <span>{branchId ? '分支 ' + branchId.slice(0, 8) : '分支待创建'}</span>
      <span className="status-divider" /><span title={clockTick === null ? undefined : `${clock} 世界秒`}>
        {formatWorldRelativeTick(clockTick, calendar?.day_seconds ?? 0, calendar?.year_days ?? 0)}
      </span>
      {view?.world.world_mode === 'story' && <span className="status-version">有主线世界</span>}
      <span className="statusbar-spacer" /><span className="status-version">版本 {view?.world.state_version ?? world.state_version}</span>
    </div>
    <div className="scene-play-grid">
      <PlaySceneCard
        departureHint={departureHeld ? (hasUnsentSpeech ? '对话框里还有待发送的话。发送或清空后即可出发。' : '消息仍待核对回执，确认后即可出发。') : undefined}
        state={state}
        loading={loading}
        viewError={Boolean(viewError)}
        stage={sceneStage}
        clockTick={clockTick}
        viewKey={JSON.stringify([worldId, branchId, playerId])}
        canPrepareAction={canPrepareSceneDraft && canPrepareAction}
        canPrepareQuery={canPrepareSceneDraft && canPrepareQuery}
        canPlanRoute={canPlanRoute}
              onPrepareDraft={(draft) => { if (canPrepareSceneDraft) prepareDraft(draft) }}
        onPrepareAction={(text, action) => { if (canPrepareSceneDraft && canPrepareAction) prepareActionDraft(text, action) }}
        onObserve={() => send(undefined, { mode: 'ask_gm', text: '观察周围', scene_observation: true })}
        onOpenCase={openCase}
        onPlanRoute={planRoute}
        onOpenInvestigation={openInvestigation}
        onOpenJourney={openJourneyStatus}
        onOpenComposer={() => {
          if (composer.current?.disabled) story.current?.scrollIntoView({ block: 'start' })
          else composer.current?.focus()
        }}
      />
      <section className="conversation-panel scene-story" aria-labelledby="play-story-title">
        <div className="conversation-head">
          <div><span className="conversation-mark"><Icon name="spark" size={16} /></span><h2 id="play-story-title">故事与对话</h2></div>
          <div className="scene-story-actions">
            <button type="button" className="scene-journey-link" onClick={() => {
              const scene = document.getElementById('play-current-scene')
              scene?.focus({ preventScroll: true })
              scene?.scrollIntoView({ block: 'start' })
            }}>返回现场</button>
            <button type="button" className="scene-journey-link" data-traveling={traveling} aria-controls="play-journey-tools"
              aria-label={traveling ? '查看行程进度、暂停原因与选择' : '打开时间推进和长行动'} onClick={openJourneyStatus}>
              <Icon name="clock" size={15} />{traveling ? '行程状态' : '时间与行动'}
            </button>
            <button type="button" className="icon-button quiet-button" aria-label="复制对话" title="复制对话" onClick={async () => {
              try {
                if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable')
                await navigator.clipboard.writeText(messages.map((message) => message.role + ': ' + message.content).join('\n\n'))
                onNotice({ kind: 'info', text: '已复制当前对话。' })
              } catch {
                onNotice({ kind: 'error', text: '无法写入剪贴板。可选中对话文字后手动复制。' })
              }
            }} disabled={!messages.length}><Icon name="copy" size={16} /></button>
          </div>
        </div>
        {Boolean(state?.story_milestones?.length) && <details className="scene-story-chronicle">
          <summary>已发生的剧情</summary>
          <ul>{state?.story_milestones?.map((milestone) => <li key={milestone.record_id}>
            <strong>{milestone.title}</strong><p>{milestone.summary}</p>
          </li>)}</ul>
        </details>}
        {worldId && branchId && playerId && view && Boolean(state?.local_challenges?.length || state?.own_report_receipts?.length) &&
          <ChallengesPanel key={`challenges:${branchId}:${playerId}`} worldId={worldId} branchId={branchId} actorId={playerId}
            version={view.branch.state_version} options={state?.local_challenges ?? []} receipts={state?.own_report_receipts ?? []} onRefresh={onRefresh} />}
        {worldId && branchId && playerId && view && Boolean(state?.local_contests?.length) &&
          <ContestsPanel key={`contests:${branchId}:${playerId}`} worldId={worldId} branchId={branchId} actorId={playerId}
            version={view.world.state_version} options={state?.local_contests ?? []} onRefresh={onRefresh} />}
        {playerDead && continuationState && (continuationState.status === 'ready' || continuationState.status === 'error') && (
          <div className="scene-continuation">
            <PlayerContinuationPanel
              currentPlayerId={playerId}
              loadError={continuationState.status === 'error' ? continuationState.error ?? '无法读取继续游玩的选项。' : null}
              options={continuationOptions}
              selectedId={selectedContinuationId}
              submitting={continuationSubmitting}
              submitError={continuationSubmitError}
              retrying={Boolean(failedContinuationRequest)}
              onSelect={(actorId) => setSelectedContinuation({ key: continuationRequestKey, actorId })}
              onContinue={() => { void submitContinuation() }}
              onRetryContinue={() => { void submitContinuation(failedContinuationRequest) }}
              onRetryOptions={() => setContinuationAttempt((attempt) => attempt + 1)}
            />
          </div>
        )}
        <div
          className="conversation-body"
          aria-label="故事记录"
          aria-live="polite"
          tabIndex={0}
          ref={story}
          onScroll={(event) => {
            const transcript = event.currentTarget
            followStory.current = transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 48
          }}
        >
          {scopedFailedRequest && <div className="message-recovery-panel" role="status">
            <div><strong>上一条消息尚未确认</strong><p>“{scopedFailedRequest.text}”</p><span>先核对后端回执；可重试时会继续使用同一请求编号。</span></div>
            <div className="message-recovery-actions">
              <button type="button" className="button button-secondary button-small" onClick={() => void checkDelivery()} disabled={sending || checkingDelivery}>
                {checkingDelivery ? '正在核对…' : '核对回执'}
              </button>
              <button type="button" className="button button-primary button-small" onClick={retryFailedRequest}
                disabled={sending || checkingDelivery || safeRetryRequestId !== scopedFailedRequest.request_id}>
                使用同一请求重试
              </button>
            </div>
          </div>}
          {loading && <div className="conversation-blank"><span className="blank-symbol"><Icon name="spinner" size={22} /></span><strong>正在读取世界状态</strong><span>正在载入当前分支及角色的可见信息。</span></div>}
          {!loading && viewError && <InlineState icon="cloud-off" title="无法读取此分支" description={viewError} action={<button className="button button-secondary button-small" onClick={onRefresh}>重新连接</button>} />}
          {!loading && conversationLoading && <div className="conversation-blank"><span className="blank-symbol"><Icon name="spinner" size={22} /></span><strong>正在读取持久对话</strong><span>正在载入当前分支的会话与历史消息。</span></div>}
          {!loading && !conversationLoading && conversationError && <InlineState icon="cloud-off" title="无法读取对话记录" description={conversationError} action={<button className="button button-secondary button-small" onClick={() => setConversationAttempt((attempt) => attempt + 1)}>重新读取</button>} />}
          {!loading && !viewError && !conversationLoading && !conversationError && messages.length === 0 && <div className="conversation-blank"><span className="blank-symbol"><Icon name="message" size={22} /></span><strong>{playerDead ? '旧旅程留在这里。' : '这一页，留给即将发生的事。'}</strong><span>{playerDead ? '你仍可向 GM 查询这个分支的历史；行动和角色对话已停用。' : '输入一句话开始。尚未发送的内容不会推进世界时间。'}</span><div className="starter-prompts"><button type="button" disabled={!canPrepareQuery || !canPrepareSceneDraft} onClick={() => prepareGmQueryDraft('我现在身处哪里？')}>我现在身处哪里？</button>{characterCanAct && <button type="button" disabled={!canPrepareAction || !canPrepareSceneDraft} onClick={() => prepareActionDraft('看看周围有什么线索。')}>看看周围有什么线索</button>}</div></div>}
          {messages.map((message) => (
            <article key={message.id} data-kind={message.kind} className={`message-row message-${message.role}`}>
              <div className="message-avatar">
                {message.role === 'player' ? <Icon name="user" size={15} /> : message.role === 'gm' ? <Icon name="spark" size={15} /> : <Icon name="alert" size={15} />}
              </div>
              <div className="message-content">
                <div className="message-meta">
                  <strong>{message.role === 'player' ? '你' : message.role === 'gm' ? 'GM' : '系统提示'}</strong>
                  {message.kind && <span>{messageKindLabel(message.kind)}</span>}
                  {message.worldEffect && <small className="message-world-effect">已写入世界</small>}
                  {message.elapsedTicks === '0' && <small className="message-no-time">时间未推进</small>}
                  {message.elapsedTicks && /^[1-9]\d*$/.test(message.elapsedTicks) && (
                    <small title={`${message.elapsedTicks} 世界秒`}>
                      已推进 {formatWorldDuration(BigInt(message.elapsedTicks), calendar?.day_seconds ?? 0, calendar?.year_days ?? 0)}
                    </small>
                  )}
                  {message.delivery === 'pending' && <small>等待确认</small>}
                  {message.delivery === 'accepted' && <small>已提交</small>}
                  {message.delivery === 'failed' && <small>未送达</small>}
                </div>
                {message.rewriteSource && worldId && conversation && conversation.actor_id === playerId ? (
                  <NarrativeRewriteText
                    key={`${conversationRequestKey}:${conversation.session_id}:${playerId}:${message.rewriteSource.requestId}`}
                    worldId={worldId}
                    source={message.rewriteSource}
                    original={message.content}
                    scopeRevision={sendScopeRevision}
                  />
                ) : message.role === 'gm' ? <NarrativeText text={message.content} /> : <p>{message.content}</p>}
                {message.role === 'gm' && message.navigationGuidance && <NavigationGuidanceCard guidance={message.navigationGuidance}
                  onPlanRoute={planRoute} onPreparePerson={prepareGuidancePerson}
                  onCheckRumor={(text) => prepareGmQueryDraft(`核实这条尚未证实的传闻：${text}。请说明来源和不确定之处。`)} />}
                <MessageReferences knowledge={state?.knowledge ?? []} references={message.references} entities={state?.entities ?? {}} promises={promises} marketOffers={marketOffers} />
                {message.references?.filter((id) => state?.knowledge?.some((entry) => entry.id === id && entry.investigation)
                  || state?.case_files?.some((file) => file.id === id)
                  || state?.own_accusation_repair_offers?.some((offer) => offer.offer_id === id)).map((id) =>
                  <button className="text-button" type="button" key={id} onClick={() => linkInvestigation(id)}>查看关联调查记录</button>)}
                {message.role === 'player' && canEditFailedMessage(message.delivery, Boolean(failedRequest)) && <button type="button" className="text-button"
                  disabled={!composerReady || Boolean(input.trim())}
                  onClick={() => { setSceneDraft(null); setInput(message.content); composer.current?.focus() }}>取回原话并编辑</button>}
                {message.jobId && <button type="button" className="text-button" onClick={openJourneyStatus}>查看行动进度和可用选项</button>}
                {message.role === 'error' && message.errorCode === 'BRANCH_BUSY' && (
                  <button type="button" className="text-button" onClick={openJourneyStatus}>查看现有长行动进度</button>
                )}
                {message.role === 'error' && failedRequest?.request_id && message.id === `error-${failedRequest.request_id}` && (
                  <><button className="retry-send" onClick={() => void checkDelivery()} disabled={sending || checkingDelivery}>{checkingDelivery ? '正在核对…' : '核对回执'}</button>
                    <button className="retry-send" onClick={retryFailedRequest} disabled={sending || checkingDelivery || safeRetryRequestId !== failedRequest?.request_id}><Icon name="refresh" size={13} />使用相同请求重试</button></>
                )}
              </div>
            </article>
          ))}
          {sendingRequest && verifiedNarrative && <NarrativeText text={verifiedNarrative} />}
          {sendingRequest && !verifiedNarrative && <div role="status" className="typing-indicator"><span /><span /><span /><em>{receivedCharacters ? `模型正在生成回复，已接收 ${receivedCharacters} 个字符，等待核对引用` : sendingRequest.scene_observation ? '正在读取角色可见的场景' : sendingRequest.case_anchor_id ? '正在登记私人案卷' : '已发送，正在等待引擎回执'}。刷新后可在本分支查看进度。</em></div>}
          {sendingRequest?.mode === 'ask_gm' && <button type="button" className="text-button" onClick={() => readOnlyStream.current?.abort()}>停止等待答复</button>}
          {recoveredPending && <div className="scene-receipt-status" role="status">{receiptRecovery?.key === receiptRecoveryKey && receiptRecovery.status === 'error'
            ? <>{receiptRecovery.error} <button type="button" className="text-button" onClick={() => setReceiptAttempt((current) => current + 1)}>手动核对状态</button></>
            : receiptRecovery?.key === receiptRecoveryKey && receiptRecovery.status === 'stalled'
              ? <>请求仍在处理中，自动核对已暂停。<button type="button" className="text-button" onClick={() => setReceiptAttempt((current) => current + 1)}>手动核对状态</button></>
              : `正在核对上次发送的消息（${receiptRecovery?.key === receiptRecoveryKey ? receiptRecovery.polls : 0}/${MESSAGE_RECEIPT_AUTO_POLL_LIMIT}），收到回执后会更新此处。`}</div>}
          {job && <div className="job-strip"><span className="job-pulse" /><span>后台任务 {job.jobId?.slice(0, 8) ?? job.commandId?.slice(0, 8) ?? ''}</span><strong>{jobStatusLabel(job.status)}</strong>
            {job.simulationProgress && <SimulationProgressCard progress={job.simulationProgress} compact />}
            {job.windowTimings && <JobTimingSummary timings={job.windowTimings} />}
          </div>}
        </div>
        <PlayComposer
          mode={modeForActor}
          input={input}
          composer={composer}
          sending={sending}
          characterCanAct={characterCanAct}
          composerReady={composerReady}
          sceneDraftStale={sceneDraftStale}
          showDraftStale={!loading && !viewError && sceneDraftStale}
          pendingActionDraft={pendingActionDraft}
          failedRequest={failedRequest}
          selectedRecipient={modeForActor === 'roleplay' && !sceneDraftStale && !sceneDraft?.dialogueTargetCleared
            ? people.find((person) => person.id === (sceneDraft?.dialogueTargetId
              ?? (sceneDraft?.source.kind === 'person' ? sceneDraft.source.id : undefined)))?.name ?? null : null}
          onClearRecipient={() => {
            if (sceneDraft?.dialogueTargetId) setSceneDraft(clearSceneDraftDialogueTarget(sceneDraft))
          }}
          conversationLoading={conversationLoading}
          conversationError={conversationError ?? null}
          playerDead={playerDead}
          profile={profile}
          profileLoading={profileLoading}
          profileError={profileError}
          onRetryProfile={() => setProfileAttempt((attempt) => attempt + 1)}
          onModeChange={setMode}
          onInputChange={(next) => {
            setInput(next)
            if (!next.trim() || (sceneDraft?.source.kind === 'observation' && next !== sceneDraft.text)) setSceneDraft(null)
          }}
          onInputKey={onInputKey}
          onSend={() => { void send() }}
          onPrepare={() => { void send({ operation: 'prepare' }) }}
          onUpdateDraft={(draft) => { void send({ operation: 'update', draft_id: draft.draft_id, revision: draft.revision }) }}
          onConfirmDraft={(draft) => { void send({ operation: 'confirm', draft_id: draft.draft_id, revision: draft.revision }) }}
          onCancelDraft={(draft) => { void send({ operation: 'cancel', draft_id: draft.draft_id, revision: draft.revision }) }}
          onClearDraft={() => { setInput(''); setSceneDraft(null); composer.current?.focus() }}
        />
      </section>
    </div>
    <PlayContextTools elementRef={journeyTools} summary={loading ? '正在读取当前角色可用的选项' : `${contextGroupCount} 类工具 · 按当前情境显示`}>
        {worldId && (branchId ?? view?.branch.branch_id) && <WorldConstraintsPanel worldId={worldId} branchId={branchId ?? view!.branch.branch_id} onUpdated={onRefresh} />}
        {departureHeld && <p className="scene-receipt-status" role="status">{hasUnsentSpeech ? '对话框里还有待发送的话。发送或清空后即可出发。' : '请先等候或核对当前消息的回执，再出发。'}</p>}
        <section className="scene-tool-group" aria-labelledby="scene-tools-journey">
          <h3 id="scene-tools-journey">行动与调查</h3>
          {worldId && <div className="scene-journey-status" role="group" aria-labelledby="long-action-title" tabIndex={-1} ref={journeyStatus}>
            <LongActionPanel worldId={worldId} branchId={branchId} currentTick={view?.branch.current_tick ?? world.current_tick} stateVersion={view?.branch.state_version ?? world.state_version} daySeconds={view?.state.calendar?.day_seconds} yearDays={view?.state.calendar?.year_days} travelOptions={state?.travel_options} travelDraftControls={travelDraftControls} itineraryRouteOptions={state?.itinerary_route_options} currentPlaceId={playerPlaceId} ownActiveTravel={state?.own_active_travel} visibleContacts={arrangementContacts} ownStudySkills={state?.own_study_skills} ownWorkAssignments={state?.own_work_assignments} marketOffers={marketOffers} marketCurrency={marketCurrency} actorId={playerId} chatLongActionJob={chatLongActionJob} onChatJobStatus={handleChatJobStatus} profile={profile} profileLoading={profileLoading} profileError={profileError} disabled={loading || Boolean(viewError) || !view || !playerId || !characterCanAct || departureHeld} onRefresh={onRefresh} onNotice={onNotice} />
          </div>}
          <div className="scene-journey-status" role="group" aria-label="调查日志" tabIndex={-1} ref={investigationStatus}>
            <InvestigationJournal
              key={`${worldId ?? ''}:${branchId ?? ''}:${playerId ?? ''}`}
              anchors={state?.available_case_anchors ?? []}
              caseFiles={state?.case_files ?? []}
              repairOffers={state?.own_accusation_repair_offers}
              playerId={playerId}
              knowledge={state?.knowledge ?? []}
              daySeconds={state?.calendar?.day_seconds}
              yearDays={state?.calendar?.year_days}
              projectionAvailable={Boolean(state && playerId)}
              loading={loading}
              viewError={Boolean(viewError)}
              inputHasText={Boolean(input.trim())}
              busy={!composerReady || !characterCanAct}
              authorMode={modeForActor === 'author'}
              onPrepareAction={prepareActionDraft}
              onOpenCase={openCase}
            />
          </div>
          {cultivationBreakthroughOptions && cultivationBreakthroughOptions.length > 0 && <RenderErrorBoundary fallback={() => <p className="scene-tool-error" role="status">突破面板暂时无法显示，其他游玩功能仍可使用。</p>}>
            <Suspense fallback={null}>
              <CultivationBreakthroughPanel
                options={cultivationBreakthroughOptions}
                canPrepareAction={canPrepareAction}
                onPrepareAction={prepareActionDraft}
              />
            </Suspense>
          </RenderErrorBoundary>}
        </section>
        {hasEconomyTools && <section className="scene-tool-group" aria-labelledby="scene-tools-economy">
          <h3 id="scene-tools-economy">生计与物资</h3>
          {Boolean((localWorkPostings?.length ?? 0) || (ownWorkAssignments?.length ?? 0)) && <OccupationsPanel
            postings={localWorkPostings}
            assignments={ownWorkAssignments}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {shipments.length > 0 && <ShipmentsPanel
            shipments={shipments}
            entities={state?.entities ?? {}}
            playerName={player?.name ?? '你'}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onReceive={(shipmentId) => prepareActionDraft('接收这份运单', { kind: 'receive_shipment', shipment_id: shipmentId })}
          />}
          {(shipmentReliefOptions?.length ?? 0) > 0 && <ShipmentReliefPanel
            options={shipmentReliefOptions}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {marketOffers.length > 0 && <MarketQuotesPanel
            offers={marketOffers}
            currencyResourceId={marketCurrency}
            canPrepareQuery={canPrepareQuery}
            onAsk={(text) => prepareGmQueryDraft(text)}
          />}
          {ownResources.length > 0 && <details className="shipment-panel">
            <summary className="shipment-panel-summary"><span><Icon name="box" size={14} />我的资源</span><small>{ownResources.length} 项</small></summary>
            <div className="shipment-list resource-list">{ownResources.map(([accountId, resource]) => <div className="resource-row" key={accountId}><span>{resource.resource_id}</span><strong>{resource.balance}</strong></div>)}</div>
          </details>}
        </section>}
        {hasRelationshipTools && <section className="scene-tool-group" aria-labelledby="scene-tools-relations">
          <h3 id="scene-tools-relations">关系与治理</h3>
          {Boolean((relationshipInvitations?.length ?? 0) || (ownMeetingReflections?.length ?? 0)) && <RelationshipInvitationsPanel
            invitations={relationshipInvitations}
            reflections={ownMeetingReflections}
            entities={state?.entities ?? {}}
            playerId={playerId}
            currentTick={view?.branch.current_tick ?? world.current_tick}
            daySeconds={calendar?.day_seconds}
            yearDays={calendar?.year_days}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {Array.isArray(rawPrivateGifts) && rawPrivateGifts.length > 0 && <PrivateGiftsPanel
            gifts={rawPrivateGifts}
            entities={state?.entities ?? {}}
            playerId={playerId}
            currentTick={view?.branch.current_tick ?? world.current_tick}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {Boolean((relationshipPartnerships?.length ?? 0) || (partnershipProposalTargetIds?.length ?? 0)
            || (relationshipDisclosureOptions?.length ?? 0) || (ownRelationshipDisclosures?.length ?? 0)) && <RelationshipPartnershipsPanel
            partnerships={relationshipPartnerships}
            proposalTargetIds={partnershipProposalTargetIds}
            disclosureOptions={relationshipDisclosureOptions}
            receivedDisclosures={ownRelationshipDisclosures}
            entities={state?.entities ?? {}}
            playerId={playerId}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {promises.length > 0 && <PromisesPanel
            promises={promises}
            entities={state?.entities ?? {}}
            promiseDataAvailable={promiseDataAvailable}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {Boolean((ownMemberships?.length ?? 0) || (ownLeadershipBallots?.length ?? 0)) && <LeadershipBallotsPanel
            memberships={ownMemberships as OwnMembership[] | null | undefined}
            ballots={ownLeadershipBallots as OwnLeadershipBallot[] | null | undefined}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {Boolean((safeConductProposalOptions?.length ?? 0) || (ownSafeConductTreaties?.length ?? 0)) && <SafeConductPanel
            proposalOptions={safeConductProposalOptions as SafeConductProposalOption[] | null | undefined}
            treaties={ownSafeConductTreaties as OwnSafeConductTreaty[] | null | undefined}
            entities={state?.entities ?? {}}
            currentTick={view?.branch.current_tick ?? world.current_tick}
            projectionAvailable={Boolean(state && playerId)}
            loading={loading}
            viewError={viewError}
            canPrepareAction={canPrepareAction}
            onPrepareAction={prepareActionDraft}
          />}
          {(combatTruceOptions || (ownCombatTruces?.length ?? 0) > 0) && <RenderErrorBoundary fallback={() => <p className="scene-tool-error" role="status">停战面板暂时无法显示，其他游玩功能仍可使用。</p>}>
            <Suspense fallback={null}>
              <CombatTrucePanel
                options={combatTruceOptions}
                truces={ownCombatTruces}
                entities={state?.entities ?? {}}
                playerId={playerId}
                projectionAvailable={Boolean(state && playerId)}
                loading={loading}
                viewError={viewError}
                canPrepareAction={canPrepareAction}
                onPrepareAction={prepareActionDraft}
              />
            </Suspense>
          </RenderErrorBoundary>}
          {(state?.institutional_credit || state?.institutional_finance) && <InstitutionalCreditPanel
            key={`${worldId ?? ''}:${branchId ?? ''}:${playerId ?? ''}`}
            credit={state?.institutional_credit}
            finance={state?.institutional_finance}
            projectionLoading={loading}
            canPrepareAction={canPrepareAction}
            canPrepareQuery={canPrepareQuery}
            onPrepareAction={prepareActionDraft}
            onPrepareQuery={prepareGmQueryDraft}
            onPreviewResolution={(action, text) => {
              if (canPrepareAction) send({ operation: 'prepare' }, { text, mode: 'action', scene_action: action })
            }}
          />}
        </section>}
        <div className="scene-tool-links">
          <button type="button" className="button button-secondary button-small" onClick={() => window.dispatchEvent(new CustomEvent<Page>('world-engine:navigate', { detail: 'world' }))}><Icon name="book" size={14} />设定档案</button>
          <button type="button" className="button button-secondary button-small" onClick={onOpenHistory}><Icon name="timeline" size={14} />历史</button>
          <button type="button" className="button button-secondary button-small" onClick={() => window.dispatchEvent(new CustomEvent<Page>('world-engine:navigate', { detail: 'operations' }))}><Icon name="pulse" size={14} />模型与运行</button>
        </div>
    </PlayContextTools>
  </section>
}

function PlayerContinuationPanel({ currentPlayerId, loadError, options, selectedId, submitting, submitError, retrying, onSelect, onContinue, onRetryContinue, onRetryOptions }: {
  currentPlayerId?: string
  loadError: string | null
  options: PlayerContinuationOptions | null
  selectedId: string
  submitting: boolean
  submitError: string | null
  retrying: boolean
  onSelect: (actorId: string) => void
  onContinue: () => void
  onRetryContinue: () => void
  onRetryOptions: () => void
}) {
  const [searchText, setSearchText] = useState('')
  const mismatchedOwner = Boolean(options && options.previous_player_id !== currentPlayerId)
  const candidates = mismatchedOwner ? [] : options?.items ?? []
  const selected = candidates.find((item) => item.actor_id === selectedId)
  const searchNeedle = searchText.trim().toLocaleLowerCase()
  const filteredCandidates = candidates.filter((candidate) =>
    !searchNeedle || `${candidate.name} ${candidate.role}`.toLocaleLowerCase().includes(searchNeedle),
  )
  const selectedIsFilteredOut = Boolean(selected && !filteredCandidates.some((candidate) => candidate.actor_id === selected.actor_id))
  return <section className="shipment-panel" aria-labelledby="continuation-title">
    <div className="shipment-panel-summary">
      <span id="continuation-title"><Icon name="user" size={14} />继续当前分支</span>
      <small>旧角色已去世</small>
    </div>
    <div className="shipment-list" aria-live="polite">
      {loadError && <InlineState
        icon="cloud-off"
        title="无法读取继续游玩的选项"
        description={loadError}
        action={<button className="button button-secondary button-small" type="button" onClick={onRetryOptions}>重新读取</button>}
      />}
      {!loadError && mismatchedOwner && <InlineState
        icon="cloud-off"
        title="分支状态已变化"
        description="当前继续选项对应另一位旧角色，请重新读取分支状态。"
        action={<button className="button button-secondary button-small" type="button" onClick={onRetryOptions}>重新读取</button>}
      />}
      {!loadError && !mismatchedOwner && options && candidates.length === 0 && <p className="shipment-empty" role="status">
        目前没有可接手的在世人物。旧角色的档案、物品和关系仍留在这个分支。
      </p>}
      {!loadError && !mismatchedOwner && candidates.length > 0 && <article className="shipment-card meeting-reflection-draft">
        <p className="promise-text">选择一名在世人物继续游玩。这里只会切换当前扮演角色；旧角色的事实、物品和关系保持原样。</p>
        {candidates.length > CONTINUATION_SEARCH_THRESHOLD && <div className="continuation-search" role="search" aria-label="搜索可接手人物">
          <label htmlFor="continuation-actor-search">
            <span>按姓名或角色筛选 · {filteredCandidates.length}/{candidates.length} 人</span>
            <input
              id="continuation-actor-search"
              type="search"
              aria-label="按姓名或角色搜索继续游玩人物"
              value={searchText}
              onChange={(event) => setSearchText(event.target.value)}
              placeholder="输入姓名或角色"
              disabled={submitting || retrying}
            />
          </label>
          {searchText && <button
            className="text-button"
            type="button"
            onClick={() => setSearchText('')}
            disabled={submitting || retrying}
            aria-label="清除人物搜索"
          >清除</button>}
        </div>}
        {candidates.length > CONTINUATION_SEARCH_THRESHOLD && searchNeedle && filteredCandidates.length === 0 && <p className="continuation-search-empty" role="status" aria-live="polite">
          没有符合“{searchText.trim()}”的在世人物。清除搜索后可查看全部人物。
        </p>}
        <label>
          <span>继续游玩的角色</span>
          <select
            className="branch-select"
            aria-label="选择继续游玩的角色"
            value={selectedId}
            onChange={(event) => onSelect(event.target.value)}
            disabled={submitting || retrying}
          >
            <option value="">选择一名在世人物</option>
            {selectedIsFilteredOut && selected && <option value={selected.actor_id}>
              当前选择 · {selected.name || '未命名人物'}{selected.role ? ` · ${selected.role}` : ''}
            </option>}
            {filteredCandidates.map((candidate: PlayerContinuationOption) => <option key={candidate.actor_id} value={candidate.actor_id}>
              {candidate.name || '未命名人物'}{candidate.role ? ` · ${candidate.role}` : ''}
            </option>)}
          </select>
        </label>
        {submitError && <p className="shipment-empty" role="alert">{submitError}</p>}
        <button
          className="button button-primary button-small"
          type="button"
          onClick={retrying ? onRetryContinue : onContinue}
          disabled={!selected || submitting}
          aria-label={retrying ? '使用相同请求重试角色切换' : `以${selected?.name ?? '所选角色'}继续当前分支`}
        >{submitting ? <><Icon name="spinner" size={14} />正在切换角色…</> : retrying ? '使用相同请求重试' : selected ? `以${selected.name || '所选角色'}继续` : '先选择一名角色'}</button>
      </article>}
    </div>
  </section>
}

function PromisesPanel({ promises, entities, promiseDataAvailable, projectionAvailable, loading, viewError, canPrepareAction, onPrepareAction }: {
  promises: OwnPromise[]
  entities: Record<string, CharacterEntity>
  promiseDataAvailable: boolean
  projectionAvailable: boolean
  loading: boolean
  viewError: string | null
  canPrepareAction: boolean
  onPrepareAction: (text: string, action?: SceneRecordAction) => void
}) {
  const activeCount = promises.filter((promise) => promise.status === 'active').length
  return <details className="shipment-panel promise-panel" aria-label="本人参与的承诺">
    <summary className="shipment-panel-summary">
      <span><Icon name="message" size={14} />我的承诺</span>
      <small>{loading ? '读取中' : !projectionAvailable ? '角色投影未载入' : !promiseDataAvailable ? '旧版投影未提供' : promises.length ? `${promises.length} 项 · ${activeCount} 项待处理` : '目前没有关联承诺'}</small>
    </summary>
    {loading && <p className="shipment-empty" role="status">正在读取承诺记录…</p>}
    {!loading && viewError && <p className="shipment-empty" role="status">无法读取当前分支的承诺记录。</p>}
    {!loading && !viewError && !projectionAvailable && <p className="shipment-empty">当前角色的世界投影尚未载入。</p>}
    {!loading && !viewError && projectionAvailable && !promiseDataAvailable && <p className="shipment-empty">当前版本的世界投影未提供承诺记录。</p>}
    {!loading && !viewError && projectionAvailable && promiseDataAvailable && promises.length === 0 && <p className="shipment-empty">目前没有与你相关的承诺记录。</p>}
    {!loading && !viewError && projectionAvailable && promises.length > 0 && <div className="shipment-list" aria-live="polite">
      {promises.map((promise, index) => {
        const promiseId = typeof promise.promise_id === 'string' && promise.promise_id.trim() ? promise.promise_id : null
        const role = promise.role === 'promisor' || promise.role === 'promisee' ? promise.role : null
        const active = promise.status === 'active'
        const counterpart = promise.counterparty_id
          ? entities[promise.counterparty_id]?.name ?? '对方资料未载入'
          : '对方资料未提供'
        const text = typeof promise.text === 'string' && promise.text.trim() ? promise.text : '承诺内容暂不可用。'
        const resourceId = typeof promise.terms?.resource_id === 'string' ? promise.terms.resource_id : null
        const quantity = promise.terms?.quantity
        const hasTerms = promise.terms?.kind === 'return_item' && resourceId !== null && quantity !== undefined && quantity !== null
        const deadline = promise.deadline_tick === undefined || promise.deadline_tick === null
          ? '期限未提供'
          : `截止 tick ${String(promise.deadline_tick)}`
        const resolvedTick = promise.resolved_tick === undefined || promise.resolved_tick === null
          ? null
          : String(promise.resolved_tick)
        const roleLabel = role === 'promisor' ? '你作出的承诺' : role === 'promisee' ? '对你作出的承诺' : '参与方未提供'
        const statusLabel = promise.status === 'breached' && promise.late_returned === true
          ? '已逾期 · 已补还'
          : promiseStatusLabel(promise.status)
        return <article className="shipment-card promise-card" key={promiseId ?? `promise-${index}`}>
          <header className="shipment-card-heading">
            <span className={`shipment-status ${promise.status === 'breached' ? 'shipment-status-spoiled' : ''}`}>{statusLabel}</span>
            <small>{roleLabel}</small>
          </header>
          <p className="promise-text">{text}</p>
          <dl className="shipment-parties">
            <div><dt>对方</dt><dd>{counterpart}</dd></div>
            <div><dt>{active ? '履行期限' : '期限'}</dt><dd>{deadline}</dd></div>
          </dl>
          {hasTerms && <div className="shipment-cargo" aria-label="承诺物资与数量">
            <div className="shipment-cargo-row"><span>{resourceId}</span><strong>{String(quantity)}</strong></div>
          </div>}
          {!active && resolvedTick !== null && <p className="shipment-remaining">结清 tick {resolvedTick}</p>}
          {promise.breach_assessment === 'blocked' && <p className="shipment-remaining">复审时发现交付障碍，到期时仍未解决。</p>}
          {promise.breach_assessment === 'refuse' && <p className="shipment-remaining">复审时具备交付条件，承诺人当时选择不履行。</p>}
          {active && promiseId && role === 'promisor' && <div className="promise-actions">
            <button
              className="button button-secondary button-small"
              onClick={() => onPrepareAction('履行归还承诺', { kind: 'fulfill_return_promise', promise_id: promiseId })}
              disabled={!canPrepareAction}
              aria-label="预览履行归还承诺"
              title={canPrepareAction ? '核对承诺后预览' : '清空待处理草稿或等待当前请求完成后再操作'}
            >准备履行</button>
          </div>}
          {active && promiseId && role === 'promisee' && <div className="promise-actions">
            <button
              className="button button-secondary button-small"
              onClick={() => onPrepareAction('解除归还承诺', { kind: 'release_return_promise', promise_id: promiseId })}
              disabled={!canPrepareAction}
              aria-label="预览解除归还承诺"
              title={canPrepareAction ? '核对承诺后预览' : '清空待处理草稿或等待当前请求完成后再操作'}
            >准备解除</button>
          </div>}
          {promise.status === 'breached' && promise.late_returned !== true && promiseId && role === 'promisor' && promise.can_return_late === true && <div className="promise-actions">
            <button
              className="button button-secondary button-small"
              onClick={() => onPrepareAction('补还逾期物资', { kind: 'late_return_promise', promise_id: promiseId })}
              disabled={!canPrepareAction}
              aria-label="预览补还逾期承诺"
              title={canPrepareAction ? '核对承诺后预览' : '清空待处理草稿或等待当前请求完成后再操作'}
            >准备补还</button>
          </div>}
        </article>
      })}
    </div>}
  </details>
}

function isOwnPromise(value: unknown): value is OwnPromise {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isMarketOfferQuote(value: unknown): value is MarketOfferQuote {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const offer = value as Partial<MarketOfferQuote>
  return typeof offer.listing_id === 'string'
    && typeof offer.resource_id === 'string'
    && typeof offer.unit_price_minor === 'string'
    && typeof offer.minimum_quantity === 'string'
}

function MarketQuotesPanel({ offers, currencyResourceId, canPrepareQuery, onAsk }: {
  offers: MarketOfferQuote[]
  currencyResourceId: string | null
  canPrepareQuery: boolean
  onAsk: (text: string) => void
}) {
  return <details className="shipment-panel market-quotes-panel" aria-label="本地市场挂牌报价">
    <summary className="shipment-panel-summary">
      <span><Icon name="box" size={14} />本地市场报价</span>
      <small>{offers.length} 条挂牌</small>
    </summary>
    <div className="shipment-list" aria-live="polite">
      {offers.map((offer) => <article className="shipment-card market-quote-card" key={offer.listing_id}>
        <header className="shipment-card-heading">
          <strong>{offer.resource_id}</strong>
          <small>挂牌报价</small>
        </header>
        <dl className="shipment-parties market-quote-values">
          <div><dt>挂牌价（最小货币单位）</dt><dd>{offer.unit_price_minor}{currencyResourceId ? ` ${currencyResourceId}` : ''}</dd></div>
          <div><dt>最低购买量</dt><dd>{offer.minimum_quantity}</dd></div>
        </dl>
        <button
          className="button button-secondary button-small shipment-receive-button market-quote-ask"
          onClick={() => onAsk(`请帮我查询这条本地挂牌报价：${offer.resource_id}（报价单 ${offer.listing_id}）。请说明挂牌价与最低购买量。`)}
          disabled={!canPrepareQuery}
          aria-label={`把询问 ${offer.resource_id} 挂牌报价的文字填入 GM 输入框`}
          title={canPrepareQuery ? '填入 GM 查询草稿；编辑后再发送' : '清空输入框或等待当前请求完成后再操作'}
        >问 GM</button>
      </article>)}
    </div>
  </details>
}

function promiseStatusLabel(status?: string) {
  return ({ active: '待履行', fulfilled: '已履行', breached: '未按期履行', released: '已解除' } as Record<string, string>)[status ?? ''] ?? '状态未提供'
}

function messagesFromConversation(items: ConversationItem[]): GameMessage[] {
  return items.flatMap((item) => {
    const status = item.status
    const playerMessage: GameMessage = {
      id: `request-${item.request_id}`,
      role: 'player',
      content: item.text,
      source: 'api',
      delivery: status === 'succeeded' ? 'accepted' : status === 'running' ? 'pending' : 'failed',
    }
    const messages: GameMessage[] = [playerMessage]
    if (status === 'succeeded' && item.result?.content) {
      messages.push({
        id: responseMessageId(item.request_id),
        role: 'gm',
        content: item.result.content,
        source: 'api',
        kind: item.result.kind,
        worldEffect: item.result.world_effect,
        elapsedTicks: item.result.elapsed_ticks,
        references: item.result.references,
        jobId: item.result.job_id,
        navigationGuidance: item.result.navigation_guidance,
        rewriteSource: narrativeRewriteSource(item.request_id, item.result.kind, item.result.rewrites),
      })
    } else if (status === 'running') {
      messages.push({ id: `pending-${item.request_id}`, role: 'system', content: '请求仍在处理中。', source: 'api' })
    } else if (status === 'failed') {
      const error = item.result?.error
      const errorMessageValue = typeof error === 'string'
        ? error
        : error && typeof error === 'object' && typeof error.message === 'string'
          ? error.message
          : undefined
      messages.push({
        id: `error-${item.request_id}`,
        role: 'error',
        content: item.result?.message ?? errorMessageValue ?? '此请求未确认完成。请先核对世界历史与调用记录。',
        source: 'api',
        errorCode: conversationErrorCode(item),
      })
    }
    return messages
  })
}

function messageKindLabel(kind: string) {
  return ({ query: '询问', hypothetical: '假设推演', action: '行动', dialogue: '角色对话', author: '作者指令', clarification: '需要澄清', intent: '意图识别' } as Record<string, string>)[kind] ?? kind
}

function describeLongAction(job: JobStatusRecord, daySeconds = 0, yearDays = 0): string {
  const parts = [`行动${jobStatusLabel(job.status)}`]
  const parse = (value: string | null | undefined) => value && /^-?\d+$/.test(value) ? BigInt(value) : null
  const from = parse(job.started_tick)
  const committed = parse(job.committed_through_tick)
  if (committed !== null) {
    parts.push(`进度已保存至 ${formatWorldRelativeTick(committed, daySeconds, yearDays)}`)
    if (from !== null && committed > from) parts.push(`自开始已过 ${formatWorldDuration(committed - from, daySeconds, yearDays)}`)
  }
  const lastArrival = job.itinerary_route?.filter((leg) => leg.arrived).at(-1)?.to_name
  if (lastArrival) parts.push(`最近确认抵达 ${lastArrival}`)
  if (job.work_progress) {
    const wages = Object.entries(job.work_progress.wages_by_resource).map(([resource, amount]) => `${amount} ${resource}`)
    if (wages.length) parts.push(`已结 ${job.work_progress.shifts_paid} 班，实发 ${wages.join('、')}`)
  }
  if (job.reason_code) parts.push(jobReasonLabel(job.reason_code))
  if (job.status === 'waiting_input') parts.push('请打开行动进度选择接下来的做法')
  return parts.join('。') + '。'
}

function jobStatusLabel(status: string) { return ({ queued: '等待中', running: '处理中', waiting_input: '等待输入', paused: '已暂停', succeeded: '已完成', failed: '失败', cancelled: '已取消', unavailable: '状态未知' } as Record<string, string>)[status] ?? status }


function NavigationGuidanceCard({ guidance, onPlanRoute, onPreparePerson, onCheckRumor }: {
  guidance: NavigationGuidance
  onPlanRoute: (routeId: string) => void
  onPreparePerson: (guidance: Extract<NavigationGuidance, { kind: 'person' }>) => void
  onCheckRumor: (text: string) => void
}) {
  if (guidance.kind === 'destination') return <div className="navigation-guidance">
    <span>建议目的地：{guidance.destination_name}。路线仍需预览和确认。</span>
    <button type="button" className="text-button" onClick={() => onPlanRoute(guidance.route_id)}>预览路线</button>
  </div>
  if (guidance.kind === 'person') return <div className="navigation-guidance">
    <span>可继续寻找或询问：{guidance.person_name}。</span>
    <button type="button" className="text-button" onClick={() => onPreparePerson(guidance)}>准备询问</button>
  </div>
  if (guidance.kind === 'rumor') return <div className="navigation-guidance" data-status="unverified">
    <span>未核实传闻：{guidance.text}</span>
    <button type="button" className="text-button" onClick={() => onCheckRumor(guidance.text)}>向 GM 核实来源</button>
  </div>
  return <div className="navigation-guidance" data-status="unknown" role="status">
    <span>路线信息尚未确认；请在到达前核对目的地和可用路线。</span>
  </div>
}


function JobTimingSummary({ timings }: { timings: NonNullable<PlayChatJob['windowTimings']> }) {
  const phases: [string, number][] = [
    ['读取', timings.read_ms], ['准备', timings.prepare_ms], ['求解', timings.resolve_ms], ['提交', timings.commit_ms],
  ]
  return <details className="job-timing-summary">
    <summary>阶段耗时</summary>
    <dl><div><dt>窗口</dt><dd>{timings.windows}</dd></div><div><dt>事件</dt><dd>{timings.events}</dd></div>
      {phases.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{formatTimingMilliseconds(value)}</dd></div>)}
    </dl><small>累计时长；模型调用时间另计。</small>
  </details>
}


function formatTimingMilliseconds(value: number) {
  return value < 1_000 ? `${value} ms` : `${(value / 1_000).toFixed(1)} s`
}
