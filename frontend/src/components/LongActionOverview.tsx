import { Icon } from './Icon'
import { LongActionDecisionPanel } from './LongActionDecisionPanel'
import { LifeArrangementPanel } from './LifeArrangementPanel'
import { RoutineStudyReadback } from './RoutineStudyReadback'
import { SimulationProgressCard } from './SimulationProgressCard'
import { jobReasonLabel } from '../utils'
import { formatTick, formatWorldDuration, formatWorldRelativeTick } from '../worldTime'
import { type LongActionProps } from './longActionTypes'
import {
  OPEN_STATUSES, WORK_REASON_CODES, formatTickDurationDetail, formatWorldTick, formatExactInteger,
  parsePositiveTravelTicks, formatJourneyTick, longJobStatusLabel, statusTone,
} from './longActionValues'
import { type LongActionJobs } from './useLongActionJobs'
import { type LongActionPlanForm } from './useLongActionPlan'

export function LongActionOverview({ source, status, plan }: {
  source: LongActionProps
  status: LongActionJobs
  plan: LongActionPlanForm
}) {
  const {
    currentTick, stateVersion, visibleContacts, actorId, onRefresh,
  } = source
  const {
    statusError, setDecisionAttempt, decisionBusy, jobsLoading, jobsError, currentJob, currentJobProgress,
    currentJobSucceededBeforeDeadline, currentJobWindowUsage, currentWorkProgress,
    currentJobHasOwnWorkReadback, currentWorkPurchaseTarget, currentWorkPurchaseAffordability,
    currentPurchaseTargetAffordable, currentPurchaseTargetUnavailable, currentWorkResume,
    currentItineraryProgress, itineraryWindowRemaining, currentJobRequiresItineraryReplan,
    currentJobCanOpenItineraryReplan, currentJobPauseGuidance, currentJobRequiresTravelReplan, currentJobStudySafetyThreshold,
    decisionsLoading, decisionLoadError, decisionItems, currentDecisionAction, currentDecisionActionError,
    applyJobStatus, answerDecision,
  } = status
  const {
    dayLength, yearLength, openItineraryReplan,
  } = plan
  return (
    <div className="long-action-overview">
      <div className="long-action-heading">
        <span className="long-action-mark"><Icon name="clock" size={17} /></span>
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />世界时间</div>
          <h2 id="long-action-title">时间推进与长行动</h2>
          <p>选择角色行动或全世界快进；进度只按后端已提交的世界时钟显示。</p>
        </div>
      </div>
      <div className="long-action-progress" aria-live="polite">
        {currentJob ? <>
          <div className={`long-action-status status-${statusTone(currentJob.status)}`}>
            <span className="long-action-status-dot" />
            <strong>{longJobStatusLabel(currentJob.status)}</strong>
            <small>{currentJob.job_type === 'simulation.world_advance' ? '全世界快进' : '角色行动'} · {currentJob.job_id.slice(0, 8)}</small>
          </div>
          {currentJob.simulation_progress && <SimulationProgressCard progress={currentJob.simulation_progress} />}
          <div className="long-action-committed"><Icon name="timeline" size={14} /><span>已知提交进度</span><strong style={{ overflowWrap: 'anywhere' }}>{currentJob.committed_through_tick === null ? '暂无' : formatWorldTick(currentJob.committed_through_tick, dayLength, yearLength)}</strong></div>
          {currentJobProgress && currentJobSucceededBeforeDeadline && currentJobWindowUsage && <div className="long-action-target-progress" aria-live="off">
            <div className="long-action-target-line"><span>已用时间窗口</span><strong style={{ overflowWrap: 'anywhere' }} title={`已用 ${formatTick(currentJobWindowUsage.used)} tick / 授权 ${formatTick(currentJobWindowUsage.maximum)} tick`}>{formatWorldDuration(currentJobWindowUsage.used, dayLength, yearLength)} / {formatWorldDuration(currentJobWindowUsage.maximum, dayLength, yearLength)}</strong></div>
            <small style={{ overflowWrap: 'anywhere' }}>已用 {formatTick(currentJobWindowUsage.used)} tick / 授权 {formatTick(currentJobWindowUsage.maximum)} tick</small>
            <small>任务在授权期限前完成。</small>
          </div>}
          {currentJobProgress && !currentJobSucceededBeforeDeadline && <div className="long-action-target-progress" aria-live="off">
            <div className="long-action-target-line"><span>任务目标</span><strong style={{ overflowWrap: 'anywhere' }}>{formatWorldRelativeTick(currentJobProgress.committed, dayLength, yearLength)} / {formatWorldRelativeTick(currentJobProgress.target, dayLength, yearLength)}</strong><b>{currentJobProgress.percent.toFixed(2)}%</b></div>
            <progress max={100} value={currentJobProgress.percent} aria-label={`世界时钟提交进度 ${currentJobProgress.percent.toFixed(2)}%`} />
            <small style={{ overflowWrap: 'anywhere' }}>起点 {formatWorldRelativeTick(currentJobProgress.started, dayLength, yearLength)}；仅按后端已提交时钟计算。</small>
          </div>}
          {!currentJobProgress && currentJob.target_tick && <div className="long-action-target-line long-action-target-unavailable"><span>任务目标</span><strong style={{ overflowWrap: 'anywhere' }}>{formatWorldTick(currentJob.target_tick, dayLength, yearLength)}</strong><small style={{ overflowWrap: 'anywhere' }}>当前 API 记录未提供可计算进度的完整起点；目标 tick {currentJob.target_tick}。</small></div>}
          {currentWorkProgress && <div className="long-action-target-progress" aria-label="本人班次工资结算回执">
            <div className="long-action-target-line"><span>已结算班次</span><strong>{currentWorkProgress.shifts_paid.toLocaleString('zh-HK')} 班</strong></div>
            {Object.entries(currentWorkProgress.wages_by_resource).sort(([left], [right]) => left.localeCompare(right)).map(([resourceId, amount]) => <div className="long-action-target-line" key={resourceId}>
              <span>累计工资 · {resourceId}</span><strong>{amount}</strong>
            </div>)}
            {Object.keys(currentWorkProgress.wages_by_resource).length === 0 && <small>尚无已结算工资。</small>}
            <div className="long-action-target-line"><span>最近发薪时间</span><strong>{currentWorkProgress.last_paid_tick.trim() ? formatWorldTick(currentWorkProgress.last_paid_tick, dayLength, yearLength) : '尚无班次结算'}</strong></div>
            <div className="long-action-target-line"><span>最近结算后余额 · {currentWorkProgress.balance_resource_id}</span><strong>{currentWorkProgress.balance_after_last_pay}</strong></div>
            <small>班次数、工资及余额来自后端为本账号返回的结算回执。</small>
          </div>}
          {(currentWorkPurchaseTarget || currentWorkPurchaseAffordability || currentPurchaseTargetAffordable || currentPurchaseTargetUnavailable) && <div className="long-action-target-progress" aria-label="本人商品储蓄目标回执">
            {currentWorkPurchaseTarget && <>
              <div className="long-action-target-line"><span>目标商品</span><strong>{currentWorkPurchaseTarget.resource_id} × {currentWorkPurchaseTarget.quantity}</strong></div>
              <div className="long-action-target-line"><span>本地挂牌</span><strong style={{ overflowWrap: 'anywhere' }}>{currentWorkPurchaseTarget.listing_id}</strong></div>
              <div className="long-action-target-line"><span>工资币种</span><strong>{currentWorkPurchaseTarget.currency_resource_id}</strong></div>
            </>}
            {!currentWorkPurchaseTarget && currentWorkPurchaseAffordability && <>
              <div className="long-action-target-line"><span>核验挂牌</span><strong style={{ overflowWrap: 'anywhere' }}>{currentWorkPurchaseAffordability.listing_id}</strong></div>
              <div className="long-action-target-line"><span>目标数量</span><strong>{currentWorkPurchaseAffordability.quantity}</strong></div>
            </>}
            {currentWorkPurchaseAffordability && <>
              <div className="long-action-target-line"><span>完成 tick</span><strong style={{ overflowWrap: 'anywhere' }}>{formatWorldTick(currentWorkPurchaseAffordability.confirmed_tick, dayLength, yearLength)}</strong></div>
              <div className="long-action-target-line"><span>完成时商品总报价（最小货币单位）</span><strong>{formatExactInteger(currentWorkPurchaseAffordability.total_price_minor)} {currentWorkPurchaseAffordability.currency_resource_id}</strong></div>
              <div className="long-action-target-line"><span>完成时现金余额</span><strong>{currentWorkPurchaseAffordability.wage_balance} {currentWorkPurchaseAffordability.currency_resource_id}</strong></div>
              <small role="status">这是完成 tick 的历史报价核验，不代表现在的价格或库存；本作业没有购买商品。</small>
            </>}
            {currentPurchaseTargetAffordable && !currentWorkPurchaseAffordability && <small role="status">后端确认在完成时挂牌报价下已达到可负担条件，工作已完成；没有购买商品。</small>}
            {currentPurchaseTargetUnavailable && <small role="status">当前挂牌或报价无法按已授权目标核验，工作已暂停。确认挂牌恢复后可尝试继续；如需更换目标，请取消此作业并重新提交。</small>}
            {!currentPurchaseTargetAffordable && !currentPurchaseTargetUnavailable && <small>这是本人工作作业的商品储蓄目标；后端会按当前报价核验，不会替你购买。</small>}
          </div>}
          {currentWorkResume && <div className="long-action-target-progress" aria-label="本人重复工作恢复记录">
            <div className="long-action-target-line"><span>暂停期间错过班次</span><strong>{currentWorkResume.skipped_shifts.toLocaleString('zh-HK')} 班</strong></div>
            <div className="long-action-target-line"><span>恢复后首班起点</span><strong>{currentWorkResume.next_shift_tick === null ? '暂无下一班' : formatWorldTick(currentWorkResume.next_shift_tick, dayLength, yearLength)}</strong></div>
          </div>}
          {currentJobStudySafetyThreshold !== null && <div className="long-action-target-progress" aria-label="本人学习安全暂停阈值">
            <div className="long-action-target-line"><span>安全暂停阈值</span><strong>{currentJobStudySafetyThreshold}</strong></div>
            <small>角色个人安全值达到或低于此值时暂停学习。</small>
          </div>}
          {currentJob.routine_study_progress && <RoutineStudyReadback
            progress={currentJob.routine_study_progress}
            daySeconds={dayLength}
            yearDays={yearLength}
          />}
          {currentItineraryProgress && <section className="journey-route" aria-label="行程路段抵达进度">
            <header><h3>行程路线</h3><span>已抵达 {currentItineraryProgress.legs_arrived} / {currentItineraryProgress.legs_total} 段</span></header>
            {OPEN_STATUSES.has(currentJob.status) && itineraryWindowRemaining !== null && <small>剩余授权时窗 {formatTickDurationDetail(itineraryWindowRemaining, dayLength, yearLength)}</small>}
            {currentJob.itinerary_route?.length === currentItineraryProgress.legs_total && <ol>
              {currentJob.itinerary_route.map((leg, index) => <li key={index} data-arrived={leg.arrived}>
                <div><strong>{leg.from_name ?? '地点未显示'} → {leg.to_name ?? '地点未显示'}</strong>
                  <span>{leg.arrived ? '已抵达' : leg.expected_arrival_tick == null ? '尚未抵达' : '在途'}</span></div>
                <small>{leg.expected_arrival_tick != null && !leg.arrived
                  ? `预计 ${formatJourneyTick(leg.expected_arrival_tick, dayLength, yearLength)} 抵达`
                  : `路线时长 ${formatTickDurationDetail(parsePositiveTravelTicks(leg.travel_ticks), dayLength, yearLength)}`}</small>
              </li>)}
            </ol>}
            {currentJob.status === 'succeeded' && currentItineraryProgress.legs_arrived < currentItineraryProgress.legs_total && <small>作业已结束，但仍有授权路段尚未抵达。</small>}
            {currentJob.status === 'succeeded' && currentItineraryProgress.legs_arrived === currentItineraryProgress.legs_total && <small>已按授权路线抵达终点。</small>}
          </section>}
          {currentJobRequiresItineraryReplan && <div className="long-action-boundary" role="status">
            <Icon name="info" size={14} />
            <span>
              这段连续行程需要重新规划，原任务无法继续。
              {currentJobPauseGuidance && <> 暂停原因：{currentJobPauseGuidance}。</>}
              请从角色当前实际所在地规划并提交新行程。
              {currentItineraryProgress && currentItineraryProgress.legs_arrived > 0
                && <> 已确认抵达的 {currentItineraryProgress.legs_arrived} 段后端进度回执会保留。</>}
            </span>
            <button type="button" className="button button-secondary button-small" onClick={openItineraryReplan}>前往新行程规划</button>
          </div>}
          {currentJob.status === 'paused' && !currentJobRequiresItineraryReplan && <div className="long-action-boundary" role="status">
            <Icon name="info" size={14} />
            <span>
              {currentJobRequiresTravelReplan
                ? currentJobPauseGuidance ?? '旅程已折返，请结束旧作业后重新规划路线。'
                : currentJobPauseGuidance && currentItineraryProgress
                ? `连续行程暂停。${currentJobPauseGuidance}`
                : currentJob.reason_code
                  ? `模拟在规则边界暂停（${currentJobPauseGuidance ?? jobReasonLabel(currentJob.reason_code)}）；该状态不表示行动已完成。`
                  : '行动已暂停；该状态不表示行动已完成。'}
              {currentJobHasOwnWorkReadback && <span>继续后将执行剩余授权班次；工资只在实际班次正式结算后计入。</span>}
              {currentItineraryProgress && currentItineraryProgress.legs_arrived > 0 && <span>已确认抵达的 {currentItineraryProgress.legs_arrived} 段后端进度回执已保留。</span>}
              {!currentJobRequiresItineraryReplan && !currentJobRequiresTravelReplan && currentJobCanOpenItineraryReplan && <span>路线条件恢复、角色仍在原定下一段起点且未超过原时限时，可尝试继续；如改道，可提交替代行程并保留旧记录与已抵达回执。</span>}
            </span>
            {currentJobCanOpenItineraryReplan && <button type="button" className="button button-secondary button-small" onClick={openItineraryReplan}>前往新行程规划</button>}
          </div>}
          {currentJob.status === 'waiting_input' && <p className="long-action-boundary" role="status"><Icon name="info" size={14} />模拟需要输入后才能继续；此界面不会替你做出裁定。</p>}
          {currentJob.status === 'waiting_input' && <LongActionDecisionPanel
            decisions={decisionItems}
            loading={decisionsLoading}
            loadError={decisionLoadError}
            busyKey={decisionBusy}
            pendingChoice={currentDecisionAction}
            actionError={currentDecisionActionError}
            onRetry={() => setDecisionAttempt((attempt) => attempt + 1)}
            onChoose={(decision, optionId) => { void answerDecision(decision, optionId) }}
          />}
          {currentJob.reason_code && currentJob.status !== 'paused' && (currentJob.status !== 'succeeded' || WORK_REASON_CODES.has(currentJob.reason_code) || ['discovered', 'nothing_hidden_found', 'search_failed'].includes(currentJob.reason_code)) && <p className="long-action-reason">{jobReasonLabel(currentJob.reason_code)}</p>}
          {currentJob.life_arrangement && <LifeArrangementPanel
            key={currentJob.job_id}
            job={currentJob}
            stateVersion={stateVersion}
            daySeconds={dayLength}
            yearDays={yearLength}
            contacts={(visibleContacts ?? []).filter((person) => person.id !== actorId && person.status === 'active')}
            onUpdated={applyJobStatus}
            onRefresh={onRefresh}
          />}
        </> : <div className="long-action-no-job">
          <span className="long-action-status-dot" />
          <span>{jobsLoading ? '正在读取本分支的行动记录…' : jobsError ? '行动记录不可用' : '本分支尚无长时间行动'}</span>
          <strong style={{ overflowWrap: 'anywhere' }} title={`tick ${currentTick}`}>{jobsLoading ? '读取中' : jobsError ? '离线' : formatWorldTick(currentTick, dayLength, yearLength)}</strong>
        </div>}
        {statusError && <p className="long-action-error" role="alert">状态同步失败：{statusError}</p>}
      </div>
    </div>
  )
}
