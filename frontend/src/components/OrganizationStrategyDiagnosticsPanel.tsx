import type {
  OrganizationStrategyDiagnostic,
  OrganizationStrategyFinding,
  OrganizationStrategyGoalDiagnostic,
  OrganizationStrategyRecordedGoalEvaluation,
  OrganizationStrategyReviewRecord,
} from '../api/types'
import { formatTick, formatWorldDuration, formatWorldRelativeTick, parseExactWorldTick } from '../worldTime'
import './OrganizationStrategyDiagnosticsPanel.css'

const findingLabels: Record<string, string> = {
  authority_blocked: '授权条件不足',
  funding_blocked: '当前资金条件不足',
  no_registered_business: '没有登记可处理的业务',
  capability_satisfied: '技能要求已达到',
  qualified_beneficiary_missing: '没有发现符合条件的受益对象',
  invitation_pending: '相关邀请或申请仍在等待处理',
  timing_mismatch: '当前时机不符合目标条件',
  previous_review_feedback: '本次评估纳入了上次复审反馈',
  currently_feasible: '当前条件允许执行登记动作',
  unknown: '现有资料不足，暂时无法判断',
}

const findingExplanations: Record<string, string> = {
  authority_blocked: '当前组织状态、章程条款、授权标记或经办人中至少一项未满足。',
  funding_blocked: '当前观察到的可用余额低于这项登记动作所需的余额。',
  no_registered_business: '策略没有登记当前诊断可评估的业务动作。',
  capability_satisfied: '当前已发现达到该技能门槛的成员；这只说明能力要求已满足。',
  qualified_beneficiary_missing: '当前没有发现符合这项目标条件的成员或服务对象。',
  invitation_pending: '仍有相关邀请或申请待处理，当前记录不把它当作已完成结果。',
  timing_mismatch: '当前时点不符合这项登记目标的时机条件。',
  previous_review_feedback: '当前评估读取了已保存的上次复审回执，并重新核对相应条件。',
  currently_feasible: '依据当前状态，登记条件与动作资源检查允许执行；这不表示动作已经发生。',
  unknown: '当前资料不足以确认条件是否满足或具体阻碍原因；未知不等于条件已满足，也不等于条件必然不满足。',
}

const reviewReasonLabels: Record<string, string> = {
  action_executed: '已记录登记动作执行',
  organization_inactive: '复审时组织未处于活跃状态',
  no_current_authority: '复审时缺少有效经办授权',
  no_conditions_met: '当时没有目标条件满足',
  insufficient_resources: '当时可用资源不足',
  action_unavailable: '条件评估通过，但当时登记动作不可用',
}

const actionLabels: Record<string, string> = {
  transfer_resource: '组织内部资源划拨',
  appoint_office_holder: '任命职务人选',
  set_work_posting_status: '调整公开岗位状态',
  provide_existing_supply: '提供已有物资或服务',
  offer_skill_development: '提供技能培养机会',
  offer_work_application: '提供求职机会',
}

const actionReceiptLabels: Record<string, string> = {
  transfer: '资源划拨',
  office_appointment: '职务任命',
  work_posting_change: '岗位状态变更',
  service_provision: '服务提供',
  skill_development_offer: '技能培养机会',
  work_application_offer: '求职机会',
}

const sourceLabels: Record<string, string> = {
  current_state_re_evaluation: '当前状态重评',
  registered_strategy_profile: '已登记的策略配置',
  persisted_review_receipt: '已保存的上次复审回执',
  current_state_snapshot_no_persisted_receipt: '当前状态（没有已保存回执）',
}

const conditionLabels: Record<string, string> = {
  previous_review_action_feedback_is: '上次复审动作反馈',
  local_service_demand_exists: '当地服务需求',
}

const evidenceLabels: Record<string, string> = {
  source: '依据来源', scope: '评估范围', reason: '记录原因',
  condition: '登记条件', kind: '条件类型', satisfied: '条件满足',
  condition_id: '条件标识', expected_feedback: '预期反馈', observed_feedback: '观察到的反馈',
  condition_satisfied: '反馈条件满足', action_kind: '登记动作', action_available: '动作资源检查',
  registered_action_kinds: '已登记动作类型', organization_active: '组织处于活跃状态',
  charter_clause_present: '章程条款已登记', authority_tag_present: '授权标记已登记',
  authorized_actor_present: '存在授权经办人', governance_revision: '治理修订号',
  source_account_id: '来源账户标识', account_id: '账户标识', observed_balance: '观察到的余额',
  required_balance: '所需余额', observed_source_balance: '当时观察到的余额',
  required_source_balance: '当时所需余额', threshold: '门槛', expected_status: '预期状态',
  status: '当前状态', active_member_count: '活跃成员数', office_holder_id: '职务人选标识',
  posting_status: '岗位状态', previous_review_index: '上次复审序号',
  previous_review_selected_goal_id: '上次选定目标标识', previous_review_reason: '上次复审原因',
  previous_review_feedback: '上次复审反馈', service_recipient_id: '服务对象标识',
  need_value: '需求值', inventory_quantity: '库存数量', active_paid_assignment_count: '有效有偿任职数',
  next_shift_wage_total: '下个班次工资总额', skill_id: '技能标识', mission_skill_floor: '使命要求技能等级',
  qualified_member_count: '达到技能门槛的成员数', registered_skill_holder_count: '登记技能持有人数',
  pending_member_count: '仍有待处理机会的成员数', cooldown_blocked_member_count: '处于冷却期的成员数',
  awaiting_practice_after_previous_offer_count: '尚未在上次机会后练习的成员数',
  posting_id: '岗位标识', pending_invitation_count: '待处理申请数',
  valid_from_tick: '有效起始时点', valid_until_tick: '有效结束时点',
  review_index: '复审序号', reviewed_tick: '复审时点', selected_goal_id: '选定目标标识',
  first_review_tick: '首次复审时点', review_interval_ticks: '复审间隔',
  max_reviews: '最大复审次数', completed_reviews: '已完成复审次数', next_review_tick: '下次计划复审时点',
  evaluation: '条件评估', conditions: '条件观测', conditions_satisfied: '登记条件全部满足',
  action_fundable: '动作资源条件满足', priority: '目标优先级',
  observed_opportunity_candidate_id: '观察到的候选对象标识',
  observed_opportunity_skill_level: '候选对象技能等级',
  observed_opportunity_trained_ticks: '候选对象训练时长',
  organization_id: '组织标识', strategy_id: '策略标识',
}

const assessmentReasons: Record<string, string> = {
  assessment_unavailable: '当前配置无法完成重评',
  goal_evaluation_missing: '缺少该目标的当前评估结果',
  conditions_not_satisfied: '登记条件未全部满足，但没有更具体的可确认原因',
  governance_unavailable: '当前治理资料不足以完成授权核对',
  candidate_evaluation_unresolved: '当前资料无法确认合适的候选对象',
  no_current_applicant_or_other_action_blocker: '当前没有申请记录，或还有其他动作阻碍',
}

type PanelProps = {
  diagnostic: OrganizationStrategyDiagnostic | null
  daySeconds: number
  yearDays: number
}

export function OrganizationStrategyDiagnosticsPanel({ diagnostic, daySeconds, yearDays }: PanelProps) {
  if (!diagnostic) {
    return <section className="organization-strategy-diagnostics" aria-labelledby="organization-strategy-diagnostics-title">
      <div className="organization-strategy-diagnostics-heading">
        <div><span className="panel-overline">AUTHOR-ONLY STRATEGY VIEW</span><h3 id="organization-strategy-diagnostics-title">组织策略诊断</h3></div>
      </div>
      <p className="organization-strategy-diagnostics-empty">当前组织没有登记的自主策略，因此没有对应的复审诊断。</p>
    </section>
  }

  const assessment = diagnostic.current_assessment
  const review = diagnostic.recorded_previous_review?.record ?? null
  const goalTitles = new Map(assessment.goals.map((goal) => [goal.goal_id, goal.title]))
  const nextReview = diagnostic.schedule.next_review_tick
  const reviewTiming = nextReview === null
    ? '已达到登记的复审次数上限'
    : diagnostic.schedule.review_due
      ? `已到计划复审时点：${formatTickValue(nextReview, daySeconds, yearDays)}`
      : `下次计划复审：${formatTickValue(nextReview, daySeconds, yearDays)}`

  return <section className="organization-strategy-diagnostics" aria-labelledby="organization-strategy-diagnostics-title">
    <div className="organization-strategy-diagnostics-heading">
      <div><span className="panel-overline">AUTHOR-ONLY STRATEGY VIEW</span><h3 id="organization-strategy-diagnostics-title">组织策略诊断</h3></div>
      <span className="organization-strategy-readonly-badge">只读 · 当前重评</span>
    </div>
    {diagnostic.organization_name && <p className="organization-strategy-organization-name">{diagnostic.organization_name}</p>}
    <p className="organization-strategy-diagnostics-intro">
      已保存的上次复审与当前状态重评分开显示。当前重评依据世界时点 {formatTickValue(assessment.as_of_tick, daySeconds, yearDays)}；它不代表正式复审已经发生，也不表示动作已经执行。
    </p>
    <dl className="organization-strategy-overview">
      <div><dt>策略使命</dt><dd>{diagnostic.strategy_title || '未提供'}</dd></div>
      <div><dt>复审进度</dt><dd>{diagnostic.schedule.completed_reviews.toLocaleString('zh-HK')} / {diagnostic.schedule.max_reviews.toLocaleString('zh-HK')} 次</dd></div>
      <div><dt>复审排程</dt><dd>{reviewTiming}</dd></div>
      <div><dt>周期</dt><dd>每 {formatDurationValue(diagnostic.schedule.review_interval_ticks, daySeconds, yearDays)}</dd></div>
    </dl>

    <div className="organization-strategy-review-columns">
      <PreviousReviewSection review={review} goalTitles={goalTitles} daySeconds={daySeconds} yearDays={yearDays} />
      <CurrentAssessmentSection assessment={assessment} daySeconds={daySeconds} yearDays={yearDays} />
    </div>
  </section>
}

function PreviousReviewSection({ review, goalTitles, daySeconds, yearDays }: {
  review: OrganizationStrategyReviewRecord | null
  goalTitles: Map<string, string>
  daySeconds: number
  yearDays: number
}) {
  if (!review) {
    return <article className="organization-strategy-review-block">
      <h4>上次已保存复审</h4>
      <p className="organization-strategy-empty-note">尚无已保存的复审回执。右侧只展示当前状态重评。</p>
    </article>
  }

  const selectedGoal = review.selected_goal_id
    ? goalTitles.get(review.selected_goal_id) ?? `目标标识 ${review.selected_goal_id}`
    : '未记录选定目标'
  const actionReceipts = Object.entries(actionReceiptLabels)
    .filter(([key]) => review[key] !== undefined && review[key] !== null)
    .map(([, label]) => label)

  return <article className="organization-strategy-review-block">
    <h4>上次已保存复审</h4>
    <p className="organization-strategy-source-note">这是世界中已经保存的历史回执，不是本次读取时重新生成的结果。</p>
    <dl className="organization-strategy-facts">
      <div><dt>复审序号</dt><dd>第 {review.review_index.toLocaleString('zh-HK')} 次</dd></div>
      <div><dt>记录时点</dt><dd>{formatTickValue(review.reviewed_tick, daySeconds, yearDays)}</dd></div>
      <div><dt>当时结果</dt><dd>{reviewReasonLabels[review.reason] ?? '其他已保存复审结果'}</dd></div>
      <div><dt>目标</dt><dd>{selectedGoal}</dd></div>
      <div><dt>动作回执</dt><dd>{actionReceipts.length ? actionReceipts.join('、') : '没有单独的动作回执字段'}</dd></div>
    </dl>
    {review.goal_evaluations.length > 0 && <details className="organization-strategy-details">
      <summary>查看当时各目标的条件记录（{review.goal_evaluations.length} 项）</summary>
      <div className="organization-strategy-history-goals">
        {review.goal_evaluations.map((evaluation) => <RecordedGoalEvaluation
          key={evaluation.goal_id}
          evaluation={evaluation}
          goalTitle={goalTitles.get(evaluation.goal_id)}
          daySeconds={daySeconds}
          yearDays={yearDays}
        />)}
      </div>
    </details>}
  </article>
}

function RecordedGoalEvaluation({ evaluation, goalTitle, daySeconds, yearDays }: {
  evaluation: OrganizationStrategyRecordedGoalEvaluation
  goalTitle?: string
  daySeconds: number
  yearDays: number
}) {
  return <div className="organization-strategy-history-goal">
    <div className="organization-strategy-goal-heading">
      <strong>{goalTitle ?? actionLabels[evaluation.action_kind] ?? '已登记目标'}</strong>
      <span>{evaluation.conditions_satisfied ? '当时条件全部满足' : '当时条件未全部满足'}</span>
    </div>
    <p>动作：{actionLabels[evaluation.action_kind] ?? '登记动作'}</p>
    {evaluation.conditions.length > 0
      ? <EvidenceList value={evaluation.conditions} daySeconds={daySeconds} yearDays={yearDays} />
      : <p className="organization-strategy-empty-note">回执没有附带条件明细。</p>}
  </div>
}

function CurrentAssessmentSection({ assessment, daySeconds, yearDays }: {
  assessment: OrganizationStrategyDiagnostic['current_assessment']
  daySeconds: number
  yearDays: number
}) {
  return <article className="organization-strategy-review-block organization-strategy-current">
    <h4>当前状态重评</h4>
    <p className="organization-strategy-source-note">按当前状态重新核对，不会改写上次回执。</p>
    <dl className="organization-strategy-facts">
      <div><dt>组织状态</dt><dd>{assessment.organization_active ? '活跃' : '非活跃'}</dd></div>
      {assessment.authority ? <>
        <div><dt>章程条款</dt><dd>{yesNo(assessment.authority.charter_clause_present)}</dd></div>
        <div><dt>授权标记</dt><dd>{yesNo(assessment.authority.authority_tag_present)}</dd></div>
        <div><dt>授权经办人</dt><dd>{yesNo(assessment.authority.authorized_actor_present)}</dd></div>
        <div><dt>治理修订号</dt><dd>{assessment.authority.governance_revision ?? '未提供'}</dd></div>
      </> : <div><dt>授权核对</dt><dd>当前资料不足以完成核对</dd></div>}
    </dl>
    <FindingList findings={assessment.findings} daySeconds={daySeconds} yearDays={yearDays} />
    {assessment.goals.length > 0 ? <div className="organization-strategy-current-goals">
      <h5>登记目标逐项核对</h5>
      {assessment.goals.map((goal) => <CurrentGoal key={goal.goal_id} goal={goal} daySeconds={daySeconds} yearDays={yearDays} />)}
    </div> : <p className="organization-strategy-empty-note">当前策略没有返回可评估目标。</p>}
  </article>
}

function CurrentGoal({ goal, daySeconds, yearDays }: {
  goal: OrganizationStrategyGoalDiagnostic
  daySeconds: number
  yearDays: number
}) {
  const conditions = goal.evaluation?.conditions ?? []
  return <section className="organization-strategy-goal">
    <div className="organization-strategy-goal-heading">
      <strong>{goal.title || '未命名目标'}</strong>
      <span>{actionLabels[goal.action_kind] ?? '已登记动作'}</span>
    </div>
    <dl className="organization-strategy-facts organization-strategy-goal-status">
      <div><dt>登记条件</dt><dd>{goal.conditions_satisfied === null ? '未能评估' : goal.conditions_satisfied ? '当前满足' : '未全部满足'}</dd></div>
      <div><dt>动作资源检查</dt><dd>{goal.action_available === null ? '未能评估' : goal.action_available ? '通过' : '未通过'}</dd></div>
    </dl>
    <FindingList findings={goal.findings} daySeconds={daySeconds} yearDays={yearDays} compact />
    {conditions.length > 0 && <details className="organization-strategy-details">
      <summary>查看全部登记条件观测（{conditions.length} 项）</summary>
      <EvidenceList value={conditions} daySeconds={daySeconds} yearDays={yearDays} />
    </details>}
  </section>
}

function FindingList({ findings, daySeconds, yearDays, compact = false }: {
  findings: OrganizationStrategyFinding[]
  daySeconds: number
  yearDays: number
  compact?: boolean
}) {
  if (!findings.length) return <p className="organization-strategy-empty-note">没有返回额外的原因记录。</p>
  return <ul className="organization-strategy-findings">
    {findings.map((finding, index) => <li key={`${finding.code}:${finding.title}:${index}`} className={finding.code === 'unknown' ? 'is-unknown' : ''}>
      <div className="organization-strategy-finding-heading">
        <strong>{findingLabels[finding.code] ?? '其他诊断线索'}</strong>
        {finding.title && !compact && <span>关联：{finding.title}</span>}
      </div>
      <p>{findingExplanations[finding.code] ?? '请结合下方观测核对该条线索；没有列出的结论不会由界面推断。'}</p>
      <EvidenceList value={finding.evidence} daySeconds={daySeconds} yearDays={yearDays} />
    </li>)}
  </ul>
}

function EvidenceList({ value, daySeconds, yearDays }: {
  value: unknown
  daySeconds: number
  yearDays: number
}) {
  if (value === null || value === undefined) return <span className="organization-strategy-no-evidence">没有附带观测值。</span>
  if (Array.isArray(value)) {
    return value.length ? <ul className="organization-strategy-evidence-array">
      {value.map((item, index) => <li key={index}><EvidenceValue value={item} field="" daySeconds={daySeconds} yearDays={yearDays} /></li>)}
    </ul> : <span className="organization-strategy-no-evidence">没有附带观测值。</span>
  }
  if (typeof value !== 'object') return <span>{displayEvidenceValue(value, '', daySeconds, yearDays)}</span>
  const entries = Object.entries(value as Record<string, unknown>).filter(([, item]) => item !== undefined && item !== null)
  if (!entries.length) return <span className="organization-strategy-no-evidence">没有附带观测值。</span>
  return <dl className="organization-strategy-evidence">
    {entries.map(([field, item]) => <div key={field}><dt>{evidenceLabels[field] ?? field.replaceAll('_', ' ')}</dt><dd><EvidenceValue value={item} field={field} daySeconds={daySeconds} yearDays={yearDays} /></dd></div>)}
  </dl>
}

function EvidenceValue({ value, field, daySeconds, yearDays }: {
  value: unknown
  field: string
  daySeconds: number
  yearDays: number
}) {
  if (Array.isArray(value) || (value !== null && typeof value === 'object')) {
    return <EvidenceList value={value} daySeconds={daySeconds} yearDays={yearDays} />
  }
  return <span>{displayEvidenceValue(value, field, daySeconds, yearDays)}</span>
}

function displayEvidenceValue(value: unknown, field: string, daySeconds: number, yearDays: number): string {
  if (value === null || value === undefined) return '未提供'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'number') {
    if (isTickField(field)) return formatTickValue(value, daySeconds, yearDays)
    if (isDurationField(field)) return formatDurationValue(value, daySeconds, yearDays)
    return value.toLocaleString('zh-HK')
  }
  if (typeof value !== 'string') return String(value)
  if (field === 'source') return sourceLabels[value] ?? '已记录来源'
  if (field === 'reason' || field === 'previous_review_reason') return reviewReasonLabels[value] ?? assessmentReasons[value] ?? '其他已记录原因'
  if (field === 'action_kind') return actionLabels[value] ?? '已登记动作'
  if (field === 'kind') return conditionLabels[value] ?? '其他已登记条件'
  if (field === 'registered_action_kinds') return actionLabels[value] ?? '已登记动作'
  if (field === 'status' || field === 'expected_status' || field === 'posting_status') return statusLabels[value] ?? value
  if (assessmentReasons[value]) return assessmentReasons[value]
  if (isTickField(field)) return formatTickValue(value, daySeconds, yearDays)
  if (isDurationField(field)) return formatDurationValue(value, daySeconds, yearDays)
  return value
}

const statusLabels: Record<string, string> = {
  active: '活跃', inactive: '非活跃', open: '开放', closed: '已关闭', queued: '排队中',
  completed: '已完成', cancelled: '已取消', pending: '待处理',
}

function formatTickValue(value: number | string, daySeconds: number, yearDays: number): string {
  const tick = parseExactWorldTick(value)
  return tick === null ? '无法精确读取世界时点' : `${formatWorldRelativeTick(tick, daySeconds, yearDays)}（tick ${formatTick(tick)}）`
}

function isTickField(field: string): boolean {
  return field === 'tick' || field.endsWith('_tick')
}

function isDurationField(field: string): boolean { return field.endsWith('_ticks') }

function formatDurationValue(value: number | string, daySeconds: number, yearDays: number): string {
  const ticks = parseExactWorldTick(value)
  return ticks === null ? '无法精确读取时长' : formatWorldDuration(ticks, daySeconds, yearDays)
}

function yesNo(value: boolean): string { return value ? '已找到' : '未找到' }
