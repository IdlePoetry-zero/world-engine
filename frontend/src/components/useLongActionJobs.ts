import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type JobDecision, type JobStatusRecord } from '../api/client'
import { errorMessage, jobReasonLabel } from '../utils'
import { nextStatusPollDelay, STATUS_POLL_BASE_DELAY_MS } from './statusPollTiming'
import { type ProgressRequest, type LongActionProps } from './longActionTypes'
import {
  OPEN_STATUSES, POLLED_STATUSES, isNonresumableItineraryPause, isNonresumableTravelPause, isBlockingOpenJob,
  isStructuralItineraryPause, itineraryPauseGuidance, canResumeJob, singleLegTravelReplanGuidance, readWorkProgress, readWorkPurchaseTarget,
  readWorkPurchaseAffordability, readWorkResume, readItineraryProgress, parseTick, jobRefreshCursor,
  jobTickProgress, isStudySafetyThreshold, jobStatusPollTargets, mergeTrackedProgressJob,
} from './longActionValues'

export function useLongActionJobs(props: LongActionProps) {
  const {
    worldId, branchId, currentTick, stateVersion, actorId, chatLongActionJob, onChatJobStatus, onRefresh, onNotice,
  } = props
  const scopeKey = branchId ? `${worldId}:${branchId}` : ''

  const scopedChatJobId = chatLongActionJob?.worldId === worldId
    && chatLongActionJob.branchId === branchId
    && chatLongActionJob.actorId === actorId
    ? chatLongActionJob.jobId
    : null

  const [jobsLoad, setJobsLoad] = useState<{ key: string; attempt: number; items: JobStatusRecord[]; loading: boolean; error?: string } | null>(null)
  const [selectedJob, setSelectedJob] = useState<{ key: string; id: string; manual: boolean } | null>(null)
  const [listAttempt, setListAttempt] = useState(0)
  const [submission, setSubmission] = useState<{ key: string; request: ProgressRequest } | null>(null)
  const [submissionError, setSubmissionError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [controlBusy, setControlBusy] = useState<'pause' | 'resume' | 'cancel' | null>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [decisionLoad, setDecisionLoad] = useState<{ jobId: string; attempt: number; items: JobDecision[]; loading: boolean; error?: string } | null>(null)
  const [decisionAttempt, setDecisionAttempt] = useState(0)
  const [decisionBusy, setDecisionBusy] = useState<string | null>(null)
  const [decisionActionError, setDecisionActionError] = useState<{ jobId: string; requestId: string; optionId: string; message: string } | null>(null)
  const refreshedCommitCursors = useRef(new Map<string, string>())
  const lastRefreshAt = useRef(0)
  const mounted = useRef(true)
  const notifiedChatMilestones = useRef(new Set<string>())
  const trackedChatJob = useRef<{ scopeKey: string; job: JobStatusRecord } | null>(null)
  const latestScopeKey = useRef(scopeKey)
  const jobs = jobsLoad?.key === scopeKey ? jobsLoad.items : []
  const jobsLoading = Boolean(scopeKey && (!jobsLoad || jobsLoad.key !== scopeKey || jobsLoad.attempt !== listAttempt || jobsLoad.loading))
  const jobsError = jobsLoad?.key === scopeKey && jobsLoad.attempt === listAttempt ? jobsLoad.error : undefined
  const selectedJobId = selectedJob?.key === scopeKey ? selectedJob.id : null
  const currentJob = jobs.find((job) => job.job_id === selectedJobId) ?? null
  const currentJobProgress = currentJob ? jobTickProgress(currentJob) : null
  const currentJobSucceededBeforeDeadline = currentJob?.status === 'succeeded'
    && currentJobProgress !== null
    && currentJobProgress.committed < currentJobProgress.target
  const currentJobWindowUsage = currentJobProgress ? {
    used: currentJobProgress.committed <= currentJobProgress.started
      ? 0n
      : currentJobProgress.committed >= currentJobProgress.target
        ? currentJobProgress.target - currentJobProgress.started
        : currentJobProgress.committed - currentJobProgress.started,
    maximum: currentJobProgress.target - currentJobProgress.started,
  } : null
  const currentWorkProgress = currentJob?.job_type === 'simulation.long_action'
    ? readWorkProgress(currentJob.work_progress)
    : null
  const currentJobHasOwnWorkReadback = currentJob?.job_type === 'simulation.long_action'
    && Object.prototype.hasOwnProperty.call(currentJob, 'work_progress')
  const currentWorkPurchaseTarget = currentJob && currentJobHasOwnWorkReadback
    ? readWorkPurchaseTarget(currentJob.work_purchase_target)
    : null
  const currentWorkPurchaseAffordability = currentJob && currentJobHasOwnWorkReadback
    ? readWorkPurchaseAffordability(currentJob.work_purchase_affordability, currentWorkPurchaseTarget)
    : null
  const currentPurchaseTargetAffordable = Boolean(currentJob && currentJobHasOwnWorkReadback
    && currentJob.reason_code === 'work_purchase_target_affordable')
  const currentPurchaseTargetUnavailable = Boolean(currentJob && currentJobHasOwnWorkReadback
    && currentJob.status === 'paused'
    && currentJob.reason_code === 'work_purchase_target_unavailable')
  const currentWorkResume = currentJobHasOwnWorkReadback
    ? readWorkResume(currentJob?.work_resume)
    : null
  const currentItineraryProgress = currentJob?.job_type === 'simulation.long_action'
    ? readItineraryProgress(currentJob.itinerary_progress)
    : null
  const itineraryDeadline = parseTick(currentJob?.target_tick)
  const itineraryWorldTick = parseTick(currentTick)
  const itineraryCommittedTick = parseTick(currentJob?.committed_through_tick)
  const itineraryReferenceTick = itineraryWorldTick !== null &&
    (itineraryCommittedTick === null || itineraryWorldTick > itineraryCommittedTick)
    ? itineraryWorldTick : itineraryCommittedTick
  const itineraryWindowRemaining = itineraryDeadline !== null && itineraryReferenceTick !== null
    ? itineraryDeadline > itineraryReferenceTick ? itineraryDeadline - itineraryReferenceTick : 0n
    : null
  const currentJobRequiresItineraryReplan = currentJob ? isNonresumableItineraryPause(currentJob) : false
  const currentJobRequiresTravelReplan = currentJob ? isNonresumableTravelPause(currentJob) : false
  const currentJobCanOpenItineraryReplan = currentJobRequiresItineraryReplan || currentJobRequiresTravelReplan || isStructuralItineraryPause(currentJob)
  const currentJobPauseGuidance = currentJob
    ? singleLegTravelReplanGuidance(currentJob) ?? (currentJob.reason_code
      ? currentItineraryProgress
        ? itineraryPauseGuidance(currentJob.reason_code)
        : currentJob.reason_code === 'work_purchase_target_unavailable'
          ? '商品储蓄目标当前无法核验；工作已暂停'
          : jobReasonLabel(currentJob.reason_code)
      : null)
    : null
  const currentJobStudySafetyThreshold = currentJob
    && isStudySafetyThreshold(currentJob.study_stop_safety_at_or_below)
    ? currentJob.study_stop_safety_at_or_below
    : null
  const currentJobId = currentJob?.job_id
  const currentJobStatus = currentJob?.status
  const currentDecisionLoad = decisionLoad && decisionLoad.jobId === currentJobId && decisionLoad.attempt === decisionAttempt ? decisionLoad : null
  const decisionsLoading = currentJobStatus === 'waiting_input' && (!currentDecisionLoad || currentDecisionLoad.loading)
  const decisionLoadError = currentDecisionLoad?.error
  const decisionItems = currentDecisionLoad?.items ?? []
  const currentDecisionAction = decisionActionError && decisionActionError.jobId === currentJobId ? decisionActionError : null
  const currentDecisionActionError = currentDecisionAction?.message ?? null
  const blockingJobs = jobs.filter(isBlockingOpenJob)
  const activeJob = blockingJobs[0] ?? null

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  useEffect(() => {
    latestScopeKey.current = scopeKey
  }, [scopeKey])
  const notifyChatJobStatus = useCallback((job: JobStatusRecord) => {
    if (!scopedChatJobId || job.job_id !== scopedChatJobId) return
    const milestone = ['paused', 'waiting_input', 'succeeded', 'failed', 'cancelled'].includes(job.status)
    if (milestone) {
      const key = `${scopeKey}:${job.job_id}:${job.status}:${job.updated_at}`
      if (notifiedChatMilestones.current.has(key)) return
      notifiedChatMilestones.current.add(key)
    }
    onChatJobStatus?.(job)
  }, [onChatJobStatus, scopeKey, scopedChatJobId])

  useEffect(() => {
    if (!scopeKey || !branchId) return
    let active = true
    void api.listJobs(worldId, branchId).then(({ items }) => {
      if (!active) return
      const cachedChatJob = trackedChatJob.current?.scopeKey === scopeKey
        ? trackedChatJob.current.job : null
      const progressJobs = mergeTrackedProgressJob(items, scopedChatJobId, cachedChatJob)
      const chatJob = progressJobs.find((job) => job.job_id === scopedChatJobId)
      if (chatJob && !POLLED_STATUSES.has(chatJob.status)) notifyChatJobStatus(chatJob)
      setStatusError(null)
      setJobsLoad({ key: scopeKey, attempt: listAttempt, items: progressJobs, loading: false })
      setSelectedJob((current) => {
        if (current?.key === scopeKey && current.manual && progressJobs.some((job) => job.job_id === current.id)) return current
        const activeJob = progressJobs.find(isBlockingOpenJob)
        const preferred = activeJob ?? chatJob ?? progressJobs.find((job) => OPEN_STATUSES.has(job.status)) ?? progressJobs[0]
        return preferred ? { key: scopeKey, id: preferred.job_id, manual: false } : null
      })
    }).catch((reason) => {
      if (active) setJobsLoad({ key: scopeKey, attempt: listAttempt, items: [], loading: false, error: errorMessage(reason) })
    })
    return () => { active = false }
  }, [worldId, branchId, scopeKey, listAttempt, scopedChatJobId, notifyChatJobStatus])
  const applyJobStatus = useCallback((job: JobStatusRecord) => {
    if (!mounted.current || scopeKey !== latestScopeKey.current || job.world_id !== worldId || job.branch_id !== branchId) return
    if (job.job_id === scopedChatJobId) trackedChatJob.current = { scopeKey, job }
    setJobsLoad((current) => {
      if (current?.key && current.key !== scopeKey) return current
      const previousItems = current?.key === scopeKey ? current.items : []
      const items = [job, ...previousItems.filter((item) => item.job_id !== job.job_id)]
        .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
      return { key: scopeKey, attempt: listAttempt, items, loading: false, error: undefined }
    })
    if (job.job_id === scopedChatJobId) {
      setSelectedJob((current) => current?.key === scopeKey ? current : { key: scopeKey, id: job.job_id, manual: false })
    }
    setStatusError(null)
    notifyChatJobStatus(job)
    const candidate = jobRefreshCursor(job, currentTick, stateVersion)
    if (candidate?.ahead) {
      const key = `${scopeKey}:${job.job_id}`
      const now = Date.now()
      if (job.status === 'running') {
        if (now - lastRefreshAt.current >= 4_000) {
          lastRefreshAt.current = now
          onRefresh()
        }
      } else if (refreshedCommitCursors.current.get(key) !== candidate.cursor) {
        refreshedCommitCursors.current.set(key, candidate.cursor)
        lastRefreshAt.current = now
        onRefresh()
      }
    }
  }, [branchId, currentTick, listAttempt, notifyChatJobStatus, onRefresh, scopeKey, scopedChatJobId, stateVersion, worldId])
  const scopedChatJob = jobs.find((job) => job.job_id === scopedChatJobId) ?? null
  const statusPollKey = jobStatusPollTargets(
    currentJob ? { job_id: currentJob.job_id, status: currentJob.status } : null,
    scopedChatJobId,
    scopedChatJob?.status ?? null,
  ).join('|')
  useEffect(() => {
    const pollJobIds = statusPollKey ? statusPollKey.split('|') : []
    if (!pollJobIds.length) return
    let active = true
    let inFlight = false
    let timer: number | undefined
    let delay = STATUS_POLL_BASE_DELAY_MS
    let lastSnapshot = ''
    const poll = async () => {
      if (!active || inFlight) return
      inFlight = true
      try {
        const results = await Promise.all(pollJobIds.map(async (jobId) => {
          try { return { jobId, job: await api.jobStatus(jobId), error: null as unknown } }
          catch (reason) { return { jobId, job: null, error: reason } }
        }))
        if (!active) return
        const snapshot = JSON.stringify(results.map(({ jobId, job }) => job
          ? [jobId, job.status, job.updated_at, job.simulation_progress, job.committed_through_tick,
            job.target_tick, job.reason_code, job.work_progress, job.itinerary_progress]
          : [jobId, 'unavailable']))
        delay = nextStatusPollDelay(delay, snapshot !== lastSnapshot)
        lastSnapshot = snapshot
        for (const result of results) {
          if (result.job && result.job.job_id === result.jobId && result.job.world_id === worldId && result.job.branch_id === branchId) applyJobStatus(result.job)
          else if (result.jobId === currentJobId && active) setStatusError(errorMessage(result.error))
        }
      } catch (reason) {
        if (active) setStatusError(errorMessage(reason))
        delay = nextStatusPollDelay(delay, false)
      } finally {
        inFlight = false
        if (active) timer = window.setTimeout(() => { void poll() }, delay)
      }
    }
    void poll()
    return () => { active = false; if (timer !== undefined) window.clearTimeout(timer) }
  }, [applyJobStatus, branchId, currentJobId, scopeKey, statusPollKey, worldId])
  useEffect(() => {
    if (!currentJobId || currentJobStatus !== 'waiting_input') return
    let active = true
    const jobId = currentJobId
    const attempt = decisionAttempt
    void api.jobDecisions(jobId).then(({ items }) => {
      if (active) setDecisionLoad({ jobId, attempt, items, loading: false })
    }).catch((reason) => {
      if (active) setDecisionLoad({ jobId, attempt, items: [], loading: false, error: errorMessage(reason) })
    })
    return () => { active = false }
  }, [currentJobId, currentJobStatus, decisionAttempt])

  const submit = async (request: ProgressRequest, idempotencyKey: string) => {
    if (submitting) return
    setSubmitting(true)
    setSubmissionError(null)
    try {
      const accepted = request.kind === 'world_advance'
        ? await api.startWorldAdvance(worldId, request.body, idempotencyKey)
        : await api.startLongAction(worldId, request.body, idempotencyKey)
      if (!mounted.current) return
      setSubmission(null)
      setSelectedJob({ key: scopeKey, id: accepted.job_id, manual: false })
      setListAttempt((attempt) => attempt + 1)
      onNotice({ kind: 'info', text: request.kind === 'world_advance' ? '全世界快进已提交；所有角色的变化只会显示在后端确认的进度中。' : '长时间行动已提交；世界只会显示后端确认的进度。' })
      try {
        const status = await api.jobStatus(accepted.job_id)
        applyJobStatus(status)
      } catch (reason) {
        if (mounted.current) setStatusError(errorMessage(reason))
      }
    } catch (reason) {
      if (!mounted.current) return
      setSubmissionError(errorMessage(reason))
      if (reason instanceof ApiError && reason.status < 500 && !reason.retryable) {
        setSubmission(null)
      } else {
        setSubmission({ key: idempotencyKey, request })
      }
    } finally {
      if (mounted.current) setSubmitting(false)
    }
  }

  const retrySubmission = () => {
    if (submission && !submitting) void submit(submission.request, submission.key)
  }

  const control = async (action: 'pause' | 'resume' | 'cancel') => {
    if (!currentJob || controlBusy || statusError) return
    setControlBusy(action)
    setStatusError(null)
    try {
      await api.controlJob(currentJob.job_id, action)
      if (!mounted.current) return
      const updated = await api.jobStatus(currentJob.job_id)
      applyJobStatus(updated)
    } catch (reason) {
      if (!mounted.current) return
      setStatusError(errorMessage(reason))
      // A worker can complete between polling and the control request; refresh
      // the authoritative status instead of showing the stale transition.
      try { applyJobStatus(await api.jobStatus(currentJob.job_id)) } catch { /* keep the control error visible */ }
    } finally {
      if (mounted.current) setControlBusy(null)
    }
  }
  const answerDecision = async (decision: JobDecision, optionId: string) => {
    if (!currentJobId || decisionBusy) return
    const jobId = currentJobId
    const busyKey = `${decision.request_id}:${optionId}`
    setDecisionBusy(busyKey)
    setDecisionActionError(null)
    try {
      const accepted = await api.answerJobDecision(jobId, decision.request_id, optionId)
      const acceptedReasonCode = (accepted as typeof accepted & { reason_code?: string | null }).reason_code ?? null
      if (!mounted.current) return
      setJobsLoad((current) => current?.key === scopeKey ? {
        ...current,
        items: current.items.map((job) => job.job_id === accepted.job_id
          ? { ...job, status: accepted.status, reason_code: acceptedReasonCode ?? job.reason_code, committed_through_tick: accepted.committed_through_tick ?? job.committed_through_tick }
          : job),
      } : current)
      setDecisionActionError(null)
      setDecisionAttempt((attempt) => attempt + 1)
      try {
        const updated = await api.jobStatus(jobId)
        applyJobStatus(updated)
        const reasonCode = updated.reason_code ?? acceptedReasonCode
        if (reasonCode === 'waypoint_opportunity_stale') {
          onNotice({ kind: 'info', text: jobReasonLabel('waypoint_opportunity_stale') })
        } else if (updated.status === 'paused') {
          onNotice({ kind: 'info', text: reasonCode
            ? `后端已暂停行动：${jobReasonLabel(reasonCode)}。`
            : '后端已返回行动暂停状态；请刷新以核对暂停原因。' })
        } else {
          const statusLabel: Record<string, string> = {
            queued: '排队中', running: '运行中', waiting_input: '等待输入',
            succeeded: '已完成', failed: '失败', cancelled: '已取消',
          }
          onNotice({ kind: 'info', text: `选择已提交；后端当前状态：${statusLabel[updated.status] ?? updated.status}。` })
        }
      } catch (reason) {
        if (mounted.current) {
          setStatusError(errorMessage(reason))
          if (acceptedReasonCode === 'waypoint_opportunity_stale') {
            onNotice({ kind: 'info', text: jobReasonLabel('waypoint_opportunity_stale') })
          } else if (accepted.status === 'paused') {
            onNotice({ kind: 'info', text: acceptedReasonCode
              ? `后端已暂停行动：${jobReasonLabel(acceptedReasonCode)}。`
              : '后端已返回行动暂停状态；读取暂停原因失败，暂不能确认选择是否应用。' })
          } else {
            onNotice({ kind: 'info', text: '选择已提交；读取后端最终状态失败，请稍后刷新行动状态。' })
          }
        }
      }
    } catch (reason) {
      if (mounted.current) {
        if (reason instanceof ApiError && reason.status < 500 && !reason.retryable) {
          setDecisionActionError(null)
          setDecisionAttempt((attempt) => attempt + 1)
        } else {
          setDecisionActionError({ jobId, requestId: decision.request_id, optionId, message: errorMessage(reason) })
        }
      }
    } finally {
      if (mounted.current) setDecisionBusy(null)
    }
  }
  const controlActions: ('pause' | 'resume' | 'cancel')[] = []
  if (currentJob && !statusError && !controlBusy) {
    if (currentJob.status === 'queued' || currentJob.status === 'running') controlActions.push('pause', 'cancel')
    if (currentJob.status === 'paused') {
      if (canResumeJob(currentJob)) controlActions.push('resume')
      controlActions.push('cancel')
    }
    if (currentJob.status === 'waiting_input') controlActions.push('cancel')
  }

  return {
    scopeKey, setSelectedJob, setListAttempt, submission, submissionError, submitting, controlBusy,
    statusError, setDecisionAttempt, decisionBusy, jobs, jobsLoading, jobsError, currentJob,
    currentJobProgress, currentJobSucceededBeforeDeadline, currentJobWindowUsage, currentWorkProgress,
    currentJobHasOwnWorkReadback, currentWorkPurchaseTarget, currentWorkPurchaseAffordability,
    currentPurchaseTargetAffordable, currentPurchaseTargetUnavailable, currentWorkResume,
    currentItineraryProgress, itineraryWindowRemaining, currentJobRequiresItineraryReplan,
    currentJobCanOpenItineraryReplan, currentJobPauseGuidance, currentJobRequiresTravelReplan, currentJobStudySafetyThreshold,
    decisionsLoading, decisionLoadError, decisionItems, currentDecisionAction, currentDecisionActionError,
    blockingJobs, activeJob, applyJobStatus, submit, retrySubmission, control, answerDecision,
    controlActions,
  }
}

export type LongActionJobs = ReturnType<typeof useLongActionJobs>
