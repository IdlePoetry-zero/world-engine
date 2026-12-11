import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type JobDecision, type JobStatusRecord } from '../api/client'
import { errorMessage, FOREGROUND_STATUS_POLL_INTERVAL_MS, jobReasonLabel } from '../utils'
import { type ProgressRequest, type LongActionProps } from './longActionTypes'
import {
  OPEN_STATUSES, POLLED_STATUSES, isNonresumableItineraryPause, isBlockingOpenJob,
  isStructuralItineraryPause, itineraryPauseGuidance, readWorkProgress, readWorkPurchaseTarget,
  readWorkPurchaseAffordability, readWorkResume, readItineraryProgress, parseTick, jobRefreshCursor,
  jobTickProgress, isStudySafetyThreshold,
} from './longActionValues'

export function useLongActionJobs(props: LongActionProps) {
  const {
    worldId, branchId, currentTick, stateVersion, actorId, chatLongActionJob, onRefresh, onNotice,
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
  const currentJobCanOpenItineraryReplan = currentJobRequiresItineraryReplan || isStructuralItineraryPause(currentJob)
  const currentJobPauseGuidance = currentJob?.reason_code
    ? currentItineraryProgress
      ? itineraryPauseGuidance(currentJob.reason_code)
      : currentJob.reason_code === 'work_purchase_target_unavailable'
        ? '商品储蓄目标当前无法核验；工作已暂停'
        : jobReasonLabel(currentJob.reason_code)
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
  useEffect(() => {
    if (!scopeKey || !branchId) return
    let active = true
    void api.listJobs(worldId, branchId).then(({ items }) => {
      if (!active) return
      const progressJobs = items.filter((job) => job.job_type === 'simulation.long_action' || job.job_type === 'simulation.world_advance')
      setStatusError(null)
      setJobsLoad({ key: scopeKey, attempt: listAttempt, items: progressJobs, loading: false })
      setSelectedJob((current) => {
        if (current?.key === scopeKey && current.manual && progressJobs.some((job) => job.job_id === current.id)) return current
        const active = progressJobs.find(isBlockingOpenJob)
        const chatJob = progressJobs.find((job) => job.job_id === scopedChatJobId && OPEN_STATUSES.has(job.status))
        const preferred = active ?? chatJob ?? progressJobs.find((job) => OPEN_STATUSES.has(job.status)) ?? progressJobs[0]
        return preferred ? { key: scopeKey, id: preferred.job_id, manual: false } : null
      })
    }).catch((reason) => {
      if (active) setJobsLoad({ key: scopeKey, attempt: listAttempt, items: [], loading: false, error: errorMessage(reason) })
    })
    return () => { active = false }
  }, [worldId, branchId, scopeKey, listAttempt, scopedChatJobId])
  const applyJobStatus = useCallback((job: JobStatusRecord) => {
    if (!mounted.current || scopeKey !== latestScopeKey.current) return
    setJobsLoad((current) => {
      if (current?.key !== scopeKey) return current
      const items = [job, ...current.items.filter((item) => item.job_id !== job.job_id)]
        .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
      return { ...current, attempt: listAttempt, items, loading: false, error: undefined }
    })
    setStatusError(null)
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
  }, [currentTick, listAttempt, onRefresh, scopeKey, stateVersion])
  useEffect(() => {
    if (!currentJobId || !currentJobStatus || !POLLED_STATUSES.has(currentJobStatus)) return
    let active = true
    let inFlight = false
    const poll = () => {
      if (inFlight) return
      inFlight = true
      void api.jobStatus(currentJobId).then((job) => {
        if (active) applyJobStatus(job)
      }).catch((reason) => {
        if (active) setStatusError(errorMessage(reason))
      }).finally(() => { inFlight = false })
    }
    poll()
    const timer = window.setInterval(poll, FOREGROUND_STATUS_POLL_INTERVAL_MS)
    return () => { active = false; window.clearInterval(timer) }
  }, [applyJobStatus, currentJobId, currentJobStatus])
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
      if (!currentJobRequiresItineraryReplan) controlActions.push('resume')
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
    currentJobCanOpenItineraryReplan, currentJobPauseGuidance, currentJobStudySafetyThreshold,
    decisionsLoading, decisionLoadError, decisionItems, currentDecisionAction, currentDecisionActionError,
    blockingJobs, activeJob, applyJobStatus, submit, retrySubmission, control, answerDecision,
    controlActions,
  }
}

export type LongActionJobs = ReturnType<typeof useLongActionJobs>
