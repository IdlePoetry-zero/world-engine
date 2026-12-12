import {
  type ItineraryRouteOption, type JobStatusRecord, type LongActionItineraryProgress,
  type LongActionWorkProgress, type LongActionWorkPurchaseAffordability, type LongActionWorkPurchaseTarget,
  type LongActionWorkResume, type MarketOfferQuote, type OwnStudySkill, type OwnWorkAssignment,
  type WorkShiftOffer,
} from '../api/client'
import { jobReasonLabel } from '../utils'
import { formatTick, formatWorldDuration, formatWorldRelativeTick, isValidCalendarLength } from '../worldTime'

export const OPEN_STATUSES = new Set(['queued', 'running', 'paused', 'waiting_input'])
export const POLLED_STATUSES = new Set(['queued', 'running', 'waiting_input'])

export function jobStatusPollTargets(
  selectedJob: Pick<JobStatusRecord, 'job_id' | 'status'> | null,
  scopedChatJobId: string | null,
  scopedChatJobStatus: string | null,
): string[] {
  const ids: string[] = []
  if (selectedJob && POLLED_STATUSES.has(selectedJob.status)) ids.push(selectedJob.job_id)
  if (scopedChatJobId && (scopedChatJobStatus === null || POLLED_STATUSES.has(scopedChatJobStatus))) {
    ids.push(scopedChatJobId)
  }
  return [...new Set(ids)]
}

export function mergeTrackedProgressJob(
  items: JobStatusRecord[],
  scopedChatJobId: string | null,
  fetchedChatJob: JobStatusRecord | null,
): JobStatusRecord[] {
  const progressJobs = items.filter((job) => job.job_type === 'simulation.long_action' || job.job_type === 'simulation.world_advance')
  if (scopedChatJobId && fetchedChatJob?.job_id === scopedChatJobId
    && (fetchedChatJob.job_type === 'simulation.long_action' || fetchedChatJob.job_type === 'simulation.world_advance')
    && !progressJobs.some((job) => job.job_id === scopedChatJobId)) {
    progressJobs.push(fetchedChatJob)
  }
  return progressJobs.sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
}
export function isNonresumableItineraryPause(job: JobStatusRecord): boolean {
  return job.job_type === 'simulation.long_action'
    && job.status === 'paused'
    && job.itinerary_requires_replan === true
}
export function isNonresumableTravelPause(job: JobStatusRecord): boolean {
  return job.job_type === 'simulation.long_action'
    && job.status === 'paused'
    && job.travel_replan_required === true
}
export function singleLegTravelReplanGuidance(job: JobStatusRecord): string | null {
  return isNonresumableTravelPause(job)
    ? '旅程已折返；已推进的世界时间和角色伤势都会保留，此任务不会自动重走。请结束旧作业后重新选择路线。'
    : null
}
export function canResumeJob(job: JobStatusRecord): boolean {
  return job.status === 'paused'
    && !isNonresumableItineraryPause(job)
    && !isNonresumableTravelPause(job)
}
export function isBlockingOpenJob(job: JobStatusRecord): boolean {
  return OPEN_STATUSES.has(job.status) && !isNonresumableItineraryPause(job)
}
export function isStructuralItineraryPause(job: JobStatusRecord | null): boolean {
  return job !== null
    && job.job_type === 'simulation.long_action'
    && job.status === 'paused'
    && STRUCTURAL_ITINERARY_REPLAN_REASONS.has(job.reason_code ?? '')
    && readItineraryProgress(job.itinerary_progress) !== null
}
export const WORK_REASON_CODES = new Set([
  'work_balance_target_reached',
  'work_shift_boundary_required',
  'work_shift_start_missed',
  'work_assignment_unavailable',
  'work_shift_survival_care_required',
])
const STRUCTURAL_ITINERARY_REPLAN_REASONS = new Set([
  'route_unavailable',
  'origin_unavailable',
  'destination_unavailable',
  'route_map_invalid',
  'route_not_registered',
  'route_closed',
  'route_snapshot_changed',
])
const ITINERARY_PAUSE_GUIDANCE: Record<string, string> = {
  route_access_denied: '尝试下一段时，该路线已没有有效通行许可。取得许可后可继续原行程；如需改走其他路线，请先结束当前暂停任务。',
  route_unavailable: '尝试下一段时，原登记路线当前不可用。条件恢复、角色仍在该段起点且未超过原时限时，可尝试继续；也可提交替代行程，旧记录和已抵达回执会保留。',
  origin_unavailable: '原定下一段的出发地点当前不可用。恢复后可继续原行程；如要从其他地点出发，请重新规划。',
  destination_unavailable: '原定下一段的目的地当前不可用。条件恢复后可继续；如要改去其他地点，请重新规划。',
  route_map_invalid: '原定下一段的出发地点没有可用的登记路线图。请核对路线设置后继续，或重新规划。',
  route_not_registered: '原定下一段已不在出发地点的登记路线中。请核对路线设置后继续，或重新规划。',
  route_closed: '原定下一段路线目前已关闭。路线重新开放、角色仍在该段起点且未超过原时限时，可尝试继续；也可提交替代行程，旧记录和已抵达回执会保留。',
  route_snapshot_changed: '原定下一段的路线信息已变化，与行程授权时不一致。原路线信息恢复一致、角色仍在该段起点且未超过原时限时，可尝试继续；也可提交替代行程，旧记录和已抵达回执会保留。',
  destination_not_observed: '原定下一段的目的地尚未在当前角色投影中确认可见。请先更新可见地点资料，或重新规划可见路线。',
  actor_location_changed: '角色当前地点与原定下一段的起点不一致。请按角色当前实际所在地重新规划。',
  route_hazard: '途中遇到险情，当前路段未确认抵达目的地',
  travel_journey_interrupted: '当前路段已中断，未确认抵达目的地',
  deadline_passed: '授权时限已过，尚未完成的路段未获继续授权',
  remaining_route_cannot_fit_deadline: '剩余路线无法在原授权时限内完成',
  itinerary_auto_care_resource_unavailable: '途中自动照护缺少角色自有且可用的食物或饮水。补足所需补给后可继续原行程。',
  itinerary_auto_care_unsafe: '当前位置的条件不适合已授权的自动休息或补给；处理后再继续。',
  itinerary_auto_care_boundary_required: '自动休息或补给遇到需要玩家处理的事件边界；处理该边界后再继续。',
  itinerary_auto_care_deadline: '自动休息或补给会超出本次授权时限；请取消当前作业，再重新授权更长时间窗口。',
  itinerary_auto_care_deadline_exceeded: '自动休息或补给所需时间超出本次授权时限；请取消当前作业，再重新授权更长时间窗口。',
}
export function itineraryPauseGuidance(reasonCode: string | null): string | null {
  if (!reasonCode) return null
  return ITINERARY_PAUSE_GUIDANCE[reasonCode] ?? jobReasonLabel(reasonCode)
}
const STUDY_SKILL_LABELS: Record<string, string> = {
  'skill.agriculture': '农业',
  'skill.care': '照护',
  'skill.cultivation_practice': '修习',
  'skill.investigation': '调查',
  'skill.local_knowledge': '地方知识',
  'skill.mediation': '调解',
  'skill.navigation': '导航',
  'skill.repair': '维修',
  'skill.research': '研究',
  'skill.social': '社交',
}

export function isOwnStudySkill(value: unknown): value is OwnStudySkill {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const skill = value as Partial<OwnStudySkill>
  return typeof skill.skill_id === 'string'
    && /^[a-zA-Z][a-zA-Z0-9_.-]*$/.test(skill.skill_id)
    && (typeof skill.level === 'number' ? Number.isFinite(skill.level)
      : typeof skill.level === 'string' && skill.level.trim() !== '' && Number.isFinite(Number(skill.level)))
}
export function readWorkProgress(value: unknown): LongActionWorkProgress | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  const progress = value as Partial<LongActionWorkProgress>
  const wages = progress.wages_by_resource
  if (!Number.isSafeInteger(progress.shifts_paid) || (progress.shifts_paid ?? -1) < 0
    || typeof progress.last_paid_tick !== 'string'
    || typeof progress.balance_resource_id !== 'string' || !progress.balance_resource_id.trim()
    || typeof progress.balance_after_last_pay !== 'string'
    || typeof wages !== 'object' || wages === null || Array.isArray(wages)) return null
  if (!Object.entries(wages).every(([resourceId, amount]) => resourceId.trim() !== '' && typeof amount === 'string')) return null
  return progress as LongActionWorkProgress
}
export function readWorkPurchaseTarget(value: unknown): LongActionWorkPurchaseTarget | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  const target = value as Partial<LongActionWorkPurchaseTarget>
  return typeof target.listing_id === 'string' && target.listing_id.trim() !== ''
    && typeof target.resource_id === 'string' && target.resource_id.trim() !== ''
    && typeof target.currency_resource_id === 'string' && target.currency_resource_id.trim() !== ''
    && typeof target.quantity === 'string' && isExactPositiveDecimal(target.quantity)
    ? target as LongActionWorkPurchaseTarget
    : null
}
export function readWorkPurchaseAffordability(
  value: unknown,
  target: LongActionWorkPurchaseTarget | null,
): LongActionWorkPurchaseAffordability | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  const proof = value as Partial<LongActionWorkPurchaseAffordability>
  if (typeof proof.listing_id !== 'string' || !proof.listing_id.trim()
    || typeof proof.quantity !== 'string'
    || typeof proof.currency_resource_id !== 'string' || !proof.currency_resource_id.trim()
    || typeof proof.total_price_minor !== 'string'
    || typeof proof.wage_balance !== 'string'
    || typeof proof.confirmed_tick !== 'string' || parseTick(proof.confirmed_tick) === null) return null
  const quantity = parseExactDecimal(proof.quantity)
  const totalPrice = parseExactDecimal(proof.total_price_minor)
  const wageBalance = parseExactDecimal(proof.wage_balance)
  const affordabilityComparison = compareExactDecimals(proof.wage_balance, proof.total_price_minor)
  if (quantity === null || quantity.coefficient <= 0n
    || totalPrice === null || totalPrice.coefficient < 0n || totalPrice.scale !== 0
    || wageBalance === null || affordabilityComparison === null || affordabilityComparison < 0) return null
  if (target !== null && (proof.listing_id !== target.listing_id
    || proof.currency_resource_id !== target.currency_resource_id
    || compareExactDecimals(proof.quantity, target.quantity) !== 0)) return null
  return proof as LongActionWorkPurchaseAffordability
}
export function readWorkResume(value: unknown): LongActionWorkResume | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  const resume = value as Partial<LongActionWorkResume>
  if (!Number.isSafeInteger(resume.skipped_shifts) || (resume.skipped_shifts ?? -1) < 0) return null
  if (resume.next_shift_tick !== null
    && (typeof resume.next_shift_tick !== 'string' || !/^-?\d+$/.test(resume.next_shift_tick))) return null
  return resume as LongActionWorkResume
}
export function readItineraryProgress(value: unknown): LongActionItineraryProgress | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  const progress = value as Partial<LongActionItineraryProgress>
  if (!Number.isSafeInteger(progress.legs_total) || (progress.legs_total ?? 0) < 1
    || !Number.isSafeInteger(progress.legs_arrived) || (progress.legs_arrived ?? -1) < 0
    || (progress.legs_arrived ?? 0) > (progress.legs_total ?? -1)) return null
  return progress as LongActionItineraryProgress
}
export function isItineraryRouteOption(value: unknown): value is ItineraryRouteOption {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const route = value as Partial<ItineraryRouteOption>
  return typeof route.route_id === 'string' && route.route_id.trim() !== ''
    && typeof route.from_place_id === 'string' && route.from_place_id.trim() !== ''
    && typeof route.from_place_name === 'string' && route.from_place_name.trim() !== ''
    && typeof route.to_place_id === 'string' && route.to_place_id.trim() !== ''
    && typeof route.to_place_name === 'string' && route.to_place_name.trim() !== ''
    && typeof route.travel_ticks === 'string'
    && parsePositiveTravelTicks(route.travel_ticks) !== null
}
export function isSchedulableWorkAssignment(value: unknown): value is OwnWorkAssignment & { work_shift: WorkShiftOffer } {
  if (!isOwnWorkAssignment(value) || (value.ended_tick !== undefined && value.ended_tick !== null)) return false
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.assignment_id)) return false
  return isWorkShiftOffer(value.work_shift)
    && isExactNonNegativeDecimal(value.work_shift.wage)
}
function isOwnWorkAssignment(value: unknown): value is OwnWorkAssignment {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const assignment = value as Partial<OwnWorkAssignment>
  return typeof assignment.assignment_id === 'string'
    && typeof assignment.posting_id === 'string'
    && typeof assignment.title === 'string'
    && (typeof assignment.started_tick === 'string' || typeof assignment.started_tick === 'number')
    && (typeof assignment.revision === 'string' || typeof assignment.revision === 'number')
    && (assignment.ended_tick === undefined || assignment.ended_tick === null || typeof assignment.ended_tick === 'string' || typeof assignment.ended_tick === 'number')
}
function isWorkShiftOffer(value: unknown): value is WorkShiftOffer {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const shift = value as Partial<WorkShiftOffer>
  return typeof shift.duration_seconds === 'number'
    && Number.isSafeInteger(shift.duration_seconds)
    && shift.duration_seconds > 0
    && typeof shift.resource_id === 'string'
    && shift.resource_id.trim().length > 0
    && typeof shift.wage === 'string'
    && typeof shift.can_work_shift === 'boolean'
}
export function isExactNonNegativeDecimal(value: string): boolean {
  return /^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(value.trim())
}
export function isExactPositiveDecimal(value: string): boolean {
  const decimal = parseExactDecimal(value)
  return decimal !== null && decimal.coefficient > 0n
}
function parseExactDecimal(value: string): { coefficient: bigint; scale: number } | null {
  const normalized = value.trim()
  if (!/^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(normalized)) return null
  const [whole, originalFraction = ''] = normalized.split('.')
  const fraction = originalFraction.replace(/0+$/, '')
  if (whole.length > 30 || fraction.length > 6) return null
  try {
    return { coefficient: BigInt(`${whole}${fraction}`), scale: fraction.length }
  } catch {
    return null
  }
}
export function compareExactDecimals(left: string, right: string): number | null {
  const leftDecimal = parseExactDecimal(left)
  const rightDecimal = parseExactDecimal(right)
  if (leftDecimal === null || rightDecimal === null) return null
  const scale = Math.max(leftDecimal.scale, rightDecimal.scale)
  const leftValue = leftDecimal.coefficient * (10n ** BigInt(scale - leftDecimal.scale))
  const rightValue = rightDecimal.coefficient * (10n ** BigInt(scale - rightDecimal.scale))
  return leftValue < rightValue ? -1 : leftValue > rightValue ? 1 : 0
}
export function isPurchaseTargetOffer(value: unknown): value is MarketOfferQuote {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const offer = value as Partial<MarketOfferQuote>
  return typeof offer.listing_id === 'string' && offer.listing_id.trim() !== ''
    && typeof offer.resource_id === 'string' && offer.resource_id.trim() !== ''
    && typeof offer.unit_price_minor === 'string'
    && typeof offer.minimum_quantity === 'string' && isExactPositiveDecimal(offer.minimum_quantity)
}
export function safeIntegerText(value: string): number | null {
  const normalized = value.trim()
  if (!/^-?(?:0|[1-9]\d*)$/.test(normalized)) return null
  const parsed = Number(normalized)
  return Number.isSafeInteger(parsed) ? parsed : null
}
export function formatSafeWorldDuration(seconds: number, daySeconds: number, yearDays: number): string {
  return Number.isSafeInteger(seconds) && seconds >= 0
    ? formatWorldDuration(BigInt(seconds), daySeconds, yearDays)
    : '时间未知'
}
export function formatTickDurationDetail(value: bigint | null, daySeconds: number, yearDays: number): string {
  if (value === null) return '未知'
  if (!isValidCalendarLength(daySeconds)) return `${formatTick(value)} tick`
  return `${formatWorldDuration(value, daySeconds, yearDays)}（${formatTick(value)} tick）`
}
export function studySkillOptionLabel(skill: OwnStudySkill): string {
  const name = STUDY_SKILL_LABELS[skill.skill_id] ?? skill.skill_id
  const level = typeof skill.level === 'number' ? skill.level : Number(skill.level)
  const formattedLevel = Number.isFinite(level)
    ? new Intl.NumberFormat('zh-HK', { maximumFractionDigits: 6 }).format(level)
    : String(skill.level)
  return `${name} · 等级 ${formattedLevel}`
}
export function parseTick(value: string | null | undefined): bigint | null {
  if (typeof value !== 'string' || !/^-?\d+$/.test(value)) return null
  try { return BigInt(value) } catch { return null }
}
function parseStateVersion(value: string | null | undefined): bigint | null {
  if (typeof value !== 'string' || !/^\d+$/.test(value)) return null
  try { return BigInt(value) } catch { return null }
}
export function jobRefreshCursor(
  job: JobStatusRecord,
  currentTick: string,
  stateVersion: string,
): { cursor: string; ahead: boolean } | null {
  const committedVersion = parseStateVersion(job.committed_state_version)
  const viewVersion = parseStateVersion(stateVersion)
  if (committedVersion !== null && viewVersion !== null) {
    return { cursor: `version:${committedVersion}`, ahead: committedVersion > viewVersion }
  }
  const committedTick = parseTick(job.committed_through_tick)
  const viewTick = parseTick(currentTick)
  if (committedTick !== null && viewTick !== null) {
    return { cursor: `tick:${committedTick}`, ahead: committedTick > viewTick }
  }
  if (typeof job.committed_through_tick === 'string') {
    return {
      cursor: `tick:${job.committed_through_tick}`,
      ahead: job.committed_through_tick !== currentTick,
    }
  }
  return null
}
export function formatWorldTick(value: string | null | undefined, daySeconds: number, yearDays: number): string {
  const tick = parseTick(value)
  if (tick !== null) return formatWorldRelativeTick(tick, daySeconds, yearDays)
  return value ? `无法精确读取世界时间（tick ${value}）` : '无法精确读取世界时间'
}
export function formatExactInteger(value: string): string {
  const decimal = parseExactDecimal(value)
  return decimal !== null && decimal.scale === 0 ? formatTick(decimal.coefficient) : '无法精确读取'
}
export function parsePositiveTravelTicks(value: string | number): bigint | null {
  if (typeof value === 'string' && /^[1-9]\d*$/.test(value)) {
    try { return BigInt(value) } catch { return null }
  }
  if (typeof value === 'number' && Number.isSafeInteger(value) && value > 0) return BigInt(value)
  return null
}
export function formatJourneyTick(value: string | number, daySeconds: number, yearDays: number): string {
  let tick: bigint
  if (typeof value === 'string' && /^-?\d+$/.test(value)) {
    try { tick = BigInt(value) } catch { return '未知' }
  } else if (typeof value === 'number' && Number.isSafeInteger(value)) {
    tick = BigInt(value)
  } else {
    return '超出精确显示范围'
  }
  return formatWorldRelativeTick(tick, daySeconds, yearDays)
}
export function jobTickProgress(job: JobStatusRecord): { started: bigint; target: bigint; committed: bigint; percent: number } | null {
  const started = parseTick(job.started_tick)
  const target = parseTick(job.target_tick)
  const committed = parseTick(job.committed_through_tick)
  if (started === null || target === null || committed === null || target <= started) return null
  const total = target - started
  const elapsed = committed <= started ? 0n : committed >= target ? total : committed - started
  return { started, target, committed, percent: Number((elapsed * 10_000n) / total) / 100 }
}
export function parseStudySafetyThreshold(value: string): number | null {
  const text = value.trim()
  if (!/^\d+$/.test(text)) return null
  const parsed = Number(text)
  return Number.isSafeInteger(parsed) && parsed >= 0 && parsed <= 100 ? parsed : null
}
export function isStudySafetyThreshold(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value <= 100
}
export function longJobStatusLabel(status: string): string {
  return ({ queued: '排队中', running: '模拟中', waiting_input: '等待输入', paused: '已暂停', succeeded: '已完成', failed: '失败', cancelled: '已取消' } as Record<string, string>)[status] ?? '状态未知'
}
export function statusTone(status: string): 'active' | 'attention' | 'done' | 'error' | 'quiet' {
  if (status === 'queued' || status === 'running') return 'active'
  if (status === 'paused' || status === 'waiting_input') return 'attention'
  if (status === 'succeeded') return 'done'
  if (status === 'failed') return 'error'
  return 'quiet'
}
export function formatUpdatedAt(value: string): string {
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? '时间未知' : new Intl.DateTimeFormat('zh-HK', { hour: '2-digit', minute: '2-digit' }).format(parsed)
}
