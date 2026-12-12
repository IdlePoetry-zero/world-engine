import { PricePreview } from './PricePreview'
import { Icon } from './Icon'
import { type Unit } from './useLongActionDurationForm'
import { formatWorldDuration, formatWorldRelativeTick } from '../worldTime'
import { type Activity, type TravelPlanMode, type LongActionProps } from './longActionTypes'
import {
  formatSafeWorldDuration, formatTickDurationDetail, studySkillOptionLabel, parsePositiveTravelTicks,
  formatJourneyTick,
} from './longActionValues'
import { type LongActionJobs } from './useLongActionJobs'
import { type LongActionPlanForm } from './useLongActionPlan'

export function LongActionForm({ source, status, plan }: {
  source: LongActionProps
  status: LongActionJobs
  plan: LongActionPlanForm
}) {
  const {
    worldId, branchId, currentTick, marketOffers, marketCurrency,
  } = source
  const {
    submission, submitting,
  } = status
  const {
    actorKey, setActivitySelection, setTravelRouteSelection, setTravelPlanSelection,
    setTravelItinerarySelection, setStudySkillSelection, setStudySafetyThresholdDraft,
    commitmentConflictPreference, setCommitmentConflictPreference, setWorkAssignmentSelection,
    setWorkScheduleDraft, progressMode, setProgressMode, setConfirmedWorldAdvanceKey, duration, setDuration,
    additionalDays, setAdditionalDays, unit, setUnit, amountMaximum, hasWorldDayLength, hasWorldCalendar,
    dayLength, yearLength, hasSafeDuration, baseTick, targetTickPreview, tickInRange, durationSeconds,
    validDuration, durationErrorMessage, activeJourney, availableStudySkills, availableWorkAssignments,
    selectedStudySkill, studySafetyThresholdText, studySafetyThresholdValid, localTravelOptions,
    travelPlanKey, selectedTravelRoute, unavailableSelectedRoute, hasItineraryStartOptions,
    selectedTravelMode, selectedItineraryRouteIds, selectedItineraryAutoCare, selectedItineraryRoutes,
    connectedItineraryOptions, itineraryTotalTicks, validItineraryPlan, workDraftKey,
    selectedWorkAssignment, wageCurrency, localPurchaseOffers, defaultFirstShiftTick, workScheduleValues,
    firstShiftTickNumber, firstShiftTick, repeatEveryDays, balanceTarget, balanceTargetValid,
    purchaseTargetListingId, purchaseTargetQuantity, selectedPurchaseOffer, purchaseTargetError,
    conflictingWorkSavingsGoals, currentActivity, travelTicksMinimum, workFirstShiftValid,
    travelDurationEnough, itinerarySlackTicks, worldAdvanceConfirmationKey, worldAdvanceConfirmed, canStart,
    begin,
  } = plan
  return (
    <div className="long-action-controls" id="long-action-controls" tabIndex={-1}>
      <div className="progress-mode-switch" role="group" aria-label="选择时间推进方式">
        <button type="button" className={progressMode === 'character' ? 'selected' : ''} aria-pressed={progressMode === 'character'} onClick={() => setProgressMode('character')} disabled={Boolean(submission) || submitting}>角色行动</button>
        <button type="button" className={progressMode === 'world' ? 'selected' : ''} aria-pressed={progressMode === 'world'} onClick={() => { setProgressMode('world'); setConfirmedWorldAdvanceKey('') }} disabled={Boolean(submission) || submitting}>全世界快进</button>
      </div>
      {progressMode === 'world' && <div className="world-advance-warning" role="note">
        <strong>全世界快进会结算所有角色</strong>
        <p>这段时间会同时经过所有人物，包括玩家角色；他们可能衰老、消耗资源或死亡。只有世界所有者可以提交，结果按后端已登记规则逐步结算。</p>
        <label><input type="checkbox" checked={worldAdvanceConfirmed} onChange={(event) => setConfirmedWorldAdvanceKey(event.target.checked ? worldAdvanceConfirmationKey : '')} disabled={Boolean(submission) || submitting} /><span>我已了解所有人物（包括玩家角色）都会经历这段时间及其后果。</span></label>
      </div>}
      {progressMode === 'character' && <label className="long-action-field">
        <span>活动</span>
        <select value={currentActivity} onChange={(event) => setActivitySelection({ actorKey, activity: event.target.value as Activity })} disabled={Boolean(submission) || submitting || Boolean(activeJourney)}>
          <option value="wait">等待</option>
          <option value="rest">休息</option>
          {availableStudySkills.length > 0 && <option value="study">学习</option>}
          {(activeJourney || localTravelOptions.length > 0 || hasItineraryStartOptions || unavailableSelectedRoute) && <option value="travel">旅行</option>}
          {availableWorkAssignments.length > 0 && <option value="work">按既有岗位排班工作</option>}
        </select>
      </label>}
      {progressMode === 'character'
        && ['wait', 'rest', 'travel', 'study', 'work'].includes(currentActivity)
        && validDuration
        && durationSeconds > dayLength
        && <div className="world-advance-warning" role="group" aria-label="遇到已登记约定时的处理方式">
          <strong>遇到已登记会面或承诺</strong>
          <label>
            <input
              type="radio"
              name={`commitment-conflict-${worldId}-${branchId ?? 'none'}`}
              checked={commitmentConflictPreference === 'remind'}
              onChange={() => setCommitmentConflictPreference('remind')}
              disabled={Boolean(submission) || submitting}
            />
            <span>提醒我并在边界暂停，让我决定如何处理（默认）</span>
          </label>
          <label>
            <input
              type="radio"
              name={`commitment-conflict-${worldId}-${branchId ?? 'none'}`}
              checked={commitmentConflictPreference === 'allow_miss'}
              onChange={() => setCommitmentConflictPreference('allow_miss')}
              disabled={Boolean(submission) || submitting}
            />
            <span>我明确允许错过约定并继续本次行动</span>
          </label>
          <small>
            只在本次角色行动实际遇到已登记的会面或承诺时生效；约定后果按实际发生事实结算。
            {currentActivity === 'travel' && '暂停会保留实际行程位置，不会瞬移。'}
            {currentActivity === 'work' && '排班班次进行中不会被切断；在未上班或班次起止等安全边界处理，班次内约定不会中途打断。'}
          </small>
        </div>}
      {progressMode === 'character' && currentActivity === 'travel' && !activeJourney && selectedTravelMode === 'single'
        && unavailableSelectedRoute && localTravelOptions.length === 0 && <p role="status">已选路线不可用。请回到场景查看当前可走的路线。</p>}
      {progressMode === 'character' && currentActivity === 'study' && selectedStudySkill && <label className="long-action-field">
        <span>技能</span>
        <select
          value={selectedStudySkill.skill_id}
          onChange={(event) => setStudySkillSelection({ actorKey, skillId: event.target.value })}
          disabled={Boolean(submission) || submitting}
        >
          {availableStudySkills.map((skill) => <option key={skill.skill_id} value={skill.skill_id}>
            {studySkillOptionLabel(skill)}
          </option>)}
        </select>
      </label>}
      {progressMode === 'character' && currentActivity === 'study' && <label className="long-action-field">
        <span>安全暂停阈值（可选）</span>
        <input
          type="number"
          min={0}
          max={100}
          step={1}
          inputMode="numeric"
          aria-label="学习安全暂停阈值"
          aria-describedby="study-safety-threshold-help"
          aria-invalid={!studySafetyThresholdValid}
          value={studySafetyThresholdText}
          onChange={(event) => setStudySafetyThresholdDraft({ actorKey, value: event.target.value })}
          disabled={Boolean(submission) || submitting}
          placeholder="留空则不设置"
        />
        <small id="study-safety-threshold-help">学习期间，角色本人的安全值达到或低于此阈值时暂停。范围为 0–100；留空不添加这个停止条件。</small>
        {!studySafetyThresholdValid && <small className="long-action-error" role="alert">请输入 0 到 100 之间的整数。</small>}
      </label>}
      {progressMode === 'character' && currentActivity === 'travel' && !activeJourney && (localTravelOptions.length > 0 || hasItineraryStartOptions) && <label className="long-action-field">
        <span>行程方式</span>
        <select
          value={selectedTravelMode}
          onChange={(event) => setTravelPlanSelection({ key: travelPlanKey, mode: event.target.value as TravelPlanMode })}
          disabled={Boolean(submission) || submitting}
        >
          <option value="single" disabled={localTravelOptions.length === 0}>单段路线</option>
          <option value="itinerary" disabled={!hasItineraryStartOptions}>连续行程（可见路段）</option>
        </select>
      </label>}
      {progressMode === 'character' && currentActivity === 'travel' && (activeJourney || selectedTravelMode === 'single') && (activeJourney || localTravelOptions.length > 0) && <label className="long-action-field">
        <span>路线</span>
        <select value={activeJourney?.route_id ?? selectedTravelRoute?.route_id ?? ''} onChange={(event) => setTravelRouteSelection({ key: travelPlanKey, routeId: event.target.value })} disabled={Boolean(submission) || submitting || Boolean(activeJourney)}>
          {!activeJourney && !selectedTravelRoute && <option value="" disabled>已选路线不可用，请重新选择</option>}
          {activeJourney
            ? <option value={activeJourney.route_id}>继续当前旅程 · {activeJourney.to_place_id.slice(0, 8)}</option>
            : localTravelOptions.map((option) => <option key={option.route_id} value={option.route_id}>{option.destination_name} · {formatTickDurationDetail(parsePositiveTravelTicks(option.travel_ticks), dayLength, yearLength)}</option>)}
        </select>
      </label>}
      {progressMode === 'character' && currentActivity === 'travel' && selectedTravelMode === 'itinerary' && <>
        <label className="long-action-field">
          <span>追加下一段已知路线</span>
          <select
            value=""
            onChange={(event) => {
              const routeId = event.target.value
              if (!connectedItineraryOptions.some((option) => option.route_id === routeId)) return
              setTravelItinerarySelection({
                key: travelPlanKey,
                routeIds: [...selectedItineraryRouteIds, routeId],
                autoCare: selectedItineraryAutoCare,
              })
            }}
            disabled={Boolean(submission) || submitting || connectedItineraryOptions.length === 0}
          >
            <option value="">{connectedItineraryOptions.length ? '选择从当前行程终点出发的路线' : '没有可见的连续下一段'}</option>
            {connectedItineraryOptions.map((option) => <option key={option.route_id} value={option.route_id}>
              {option.from_place_name} → {option.to_place_name} · {formatTickDurationDetail(parsePositiveTravelTicks(option.travel_ticks), dayLength, yearLength)}
            </option>)}
          </select>
          <small>{selectedItineraryRoutes.length === 0 ? '首段必须从玩家当前所在地点出发。' : `下一段必须从 ${selectedItineraryRoutes[selectedItineraryRoutes.length - 1].to_place_name} 出发。`}</small>
        </label>
        <div className="long-action-target-progress" aria-label="按顺序规划的已知行程">
          <div className="long-action-target-line"><span>行程预览</span><strong>{selectedItineraryRoutes.length} 段</strong></div>
          {selectedItineraryRoutes.map((route, index) => <div className="long-action-target-line" key={`${route.route_id}-${index}`}>
            <span>{index + 1}. {route.from_place_name} → {route.to_place_name}</span>
            <strong>{formatTickDurationDetail(parsePositiveTravelTicks(route.travel_ticks), dayLength, yearLength)}</strong>
          </div>)}
          {selectedItineraryRoutes.length === 0 && <small>尚未添加路线。只会列出当前投影提供且与行程连续的候选路线；不会补造路线。</small>}
          <div className="long-action-target-line"><span>计划纯路线移动时间</span><strong>{itineraryTotalTicks === null ? '待添加路线' : formatTickDurationDetail(itineraryTotalTicks, dayLength, yearLength)}</strong></div>
          <div className="long-action-target-line"><span>玩家授权时间窗口</span><strong style={{ overflowWrap: 'anywhere' }} title={hasSafeDuration ? `${durationSeconds.toLocaleString('zh-HK')} 秒` : undefined}>{hasSafeDuration ? formatSafeWorldDuration(durationSeconds, dayLength, yearLength) : '时长无效'}</strong></div>
          {itineraryTotalTicks !== null && <div className="long-action-target-line"><span>可用于休息、粮水与停留的余量</span><strong>{itinerarySlackTicks === null ? '待窗口有效后计算' : formatTickDurationDetail(itinerarySlackTicks, dayLength, yearLength)}</strong></div>}
          {itinerarySlackTicks !== null && <small>余量按授权窗口减纯路线移动时间计算；不估算自动自理或途中停留的实际耗时。</small>}
          <div className="long-action-actions">
            <button type="button" className="button button-secondary button-small" onClick={() => setTravelItinerarySelection({ key: travelPlanKey, routeIds: selectedItineraryRouteIds.slice(0, -1), autoCare: selectedItineraryAutoCare })} disabled={Boolean(submission) || submitting || selectedItineraryRouteIds.length === 0}>移除最后一段</button>
            <button type="button" className="button button-secondary button-small" onClick={() => setTravelItinerarySelection({ key: travelPlanKey, routeIds: [], autoCare: selectedItineraryAutoCare })} disabled={Boolean(submission) || submitting || selectedItineraryRouteIds.length === 0}>清空行程</button>
          </div>
        </div>
        <div className="world-advance-warning" role="note">
          <strong>自动休息与补给（可选）</strong>
          <label>
            <input
              type="checkbox"
              checked={selectedItineraryAutoCare}
              onChange={(event) => setTravelItinerarySelection({ key: travelPlanKey, routeIds: selectedItineraryRouteIds, autoCare: event.target.checked })}
              disabled={Boolean(submission) || submitting}
            />
            <span>允许旅途中自动休息，并消耗角色当前可用且拥有的食物和水。</span>
          </label>
          <p>此选项不允许购买补给、改道或作出其他承诺；这类情况仍需你输入。休息或补给会延迟实际抵达，下面的最低时长只加总路线旅行 tick。</p>
          {selectedItineraryAutoCare && validDuration && travelDurationEnough && itinerarySlackTicks === 0n && <small role="note">当前可用余量为 0。自动休息或补给需要路线移动之外的时间，建议增加授权窗口；只要窗口覆盖纯路线移动时间，余量为零本身不会阻止提交。</small>}
        </div>
      </>}
      {progressMode === 'character' && currentActivity === 'work' && selectedWorkAssignment && <>
        <label className="long-action-field">
          <span>任职岗位</span>
          <select
            value={selectedWorkAssignment.assignment_id}
            onChange={(event) => setWorkAssignmentSelection({ key: workDraftKey, assignmentId: event.target.value })}
            disabled={Boolean(submission) || submitting}
          >
            {availableWorkAssignments.map((assignment) => <option key={assignment.assignment_id} value={assignment.assignment_id}>
              {assignment.title} · {assignment.work_shift.wage} {assignment.work_shift.resource_id}
            </option>)}
          </select>
          <small>仅使用你当前持有、且后端投影提供已登记班次条件的任职。</small>
        </label>
        <div className="long-action-duration-summary" role="note" aria-label="已登记的班次报酬">
          <strong>已登记班次条件</strong>
            <span title={`每班 ${selectedWorkAssignment.work_shift.duration_seconds.toLocaleString()} 秒`}>每班 {formatWorldDuration(BigInt(selectedWorkAssignment.work_shift.duration_seconds), dayLength, yearLength)}</span>
          <span>报酬 {selectedWorkAssignment.work_shift.wage} {selectedWorkAssignment.work_shift.resource_id}</span>
          {!selectedWorkAssignment.work_shift.can_work_shift && <small>当前投影无法确认现在即可完成一班；岗位、地点和资源等条件仍由后端在结算时核验。</small>}
        </div>
        <label className="long-action-field">
          <span>首班开始（世界 tick）</span>
          <input
            type="text"
            inputMode="numeric"
            aria-label="首班开始世界 tick"
            value={workScheduleValues.firstShiftTick}
            onChange={(event) => setWorkScheduleDraft({ ...workScheduleValues, firstShiftTick: event.target.value })}
            disabled={Boolean(submission) || submitting}
            placeholder={defaultFirstShiftTick || '输入安全整数 tick'}
          />
          <small>{firstShiftTick === null
            ? `输入不早于当前世界 tick ${currentTick} 的安全整数。${hasWorldCalendar ? '下方会显示对应的世界历时间。' : ''}`
            : `${formatWorldRelativeTick(firstShiftTick, dayLength, yearLength)}；默认值为当前世界时刻。`}</small>
          {firstShiftTickNumber !== null && baseTick !== null && firstShiftTick !== null && firstShiftTick < baseTick && <small className="long-action-error" role="alert">首班不能早于当前世界时刻。</small>}
          {firstShiftTickNumber !== null && !workFirstShiftValid && firstShiftTick !== null && baseTick !== null && firstShiftTick >= baseTick && <small className="long-action-error" role="alert">首班及完整班次必须在本次工作期限结束前完成。</small>}
        </label>
        <label className="long-action-field">
          <span>重复间隔（世界日）</span>
          <input
            type="number"
            min={1}
            max={Number.MAX_SAFE_INTEGER}
            step={1}
            aria-label="重复间隔世界日"
            value={workScheduleValues.repeatEveryDays}
            placeholder="输入正整数天数"
            onChange={(event) => setWorkScheduleDraft({ ...workScheduleValues, repeatEveryDays: event.target.value })}
            disabled={Boolean(submission) || submitting}
          />
          <small>按世界日历间隔重复，不会把其他日期自动改成工作日。</small>
          {!Number.isSafeInteger(repeatEveryDays) || repeatEveryDays <= 0 ? <small className="long-action-error" role="alert">请输入正安全整数天数。</small> : null}
        </label>
        <label className="long-action-field">
          <span>余额目标（可选）</span>
          <input
            type="text"
            inputMode="decimal"
            aria-label={`余额目标，货币 ${selectedWorkAssignment.work_shift.resource_id}`}
            value={workScheduleValues.balanceTarget}
            onChange={(event) => setWorkScheduleDraft({ ...workScheduleValues, balanceTarget: event.target.value })}
            disabled={Boolean(submission) || submitting}
            placeholder={`以 ${selectedWorkAssignment.work_shift.resource_id} 计`}
          />
          <small>使用精确十进制金额和此班次报酬货币；留空则只按期限停止。目标只约束停止条件。</small>
          {!balanceTargetValid && <small className="long-action-error" role="alert">请输入不带指数的非负精确十进制金额，例如 125.50。</small>}
        </label>
        <label className="long-action-field">
          <span>商品储蓄目标（可选）</span>
          <select
            aria-label="商品储蓄目标挂牌"
            value={purchaseTargetListingId}
            onChange={(event) => setWorkScheduleDraft({ ...workScheduleValues, purchaseTargetListingId: event.target.value })}
            disabled={Boolean(submission) || submitting}
          >
            <option value="">不设置商品储蓄目标</option>
            {purchaseTargetListingId && !selectedPurchaseOffer && <option value={purchaseTargetListingId}>所选挂牌当前不可用</option>}
            {localPurchaseOffers.map((offer) => <option key={offer.listing_id} value={offer.listing_id}>
              {offer.resource_id} · 最低 {offer.minimum_quantity} · 挂牌 {offer.listing_id.slice(0, 8)}
            </option>)}
          </select>
          {localPurchaseOffers.length > 0
            ? <small>仅可选本地投影可见、并以该岗位登记工资币种 {wageCurrency} 挂牌的商品。服务端会在提交时重新核验挂牌与报价。</small>
            : <small>{!marketOffers?.length
              ? '当前投影没有可用的本地挂牌；仍可按期限或工资余额目标停止工作。'
              : !marketCurrency
                ? '当前投影未提供可核对的挂牌币种；商品储蓄目标暂不可用。'
                : `当前没有以该岗位工资币种 ${wageCurrency} 挂牌的可见商品；仍可按期限或工资余额目标停止工作。`}</small>}
        </label>
        <label className="long-action-field">
          <span>目标商品数量</span>
          <input
            type="text"
            inputMode="decimal"
            aria-label="目标商品精确数量"
            value={workScheduleValues.purchaseTargetQuantity}
            onChange={(event) => setWorkScheduleDraft({ ...workScheduleValues, purchaseTargetQuantity: event.target.value })}
            disabled={Boolean(submission) || submitting}
            placeholder={selectedPurchaseOffer ? `正数，最低 ${selectedPurchaseOffer.minimum_quantity}` : '选择挂牌后填写'}
          />
          {purchaseTargetError && <small className="long-action-error" role="alert">{purchaseTargetError}</small>}
        </label>
        {conflictingWorkSavingsGoals && <p className="long-action-error" role="alert">余额目标与商品储蓄目标只能选择一项，请清除其中一项。</p>}
        <div className="world-advance-warning" role="note">
          <strong>提交后授权范围</strong>
          <p>按「{selectedWorkAssignment.title}」已登记班次每 {workScheduleValues.repeatEveryDays || '未设置'} 个世界日重复，首班为 {firstShiftTick === null ? '未设置' : formatWorldRelativeTick(firstShiftTick, dayLength, yearLength)}{balanceTarget ? `；余额达到 ${balanceTarget} ${selectedWorkAssignment.work_shift.resource_id} 时停止` : ''}{selectedPurchaseOffer && purchaseTargetQuantity ? `；以挂牌 ${selectedPurchaseOffer.listing_id.slice(0, 8)} 的商品 ${selectedPurchaseOffer.resource_id} × ${purchaseTargetQuantity} 为储蓄目标` : ''}。工资只以正式结算计入余额。</p>
          <p>商品储蓄目标只由服务端按当前报价核验可负担时停止，不会替你购买；挂牌不可用时会暂停。未提交前不会安排工作或发起购买。</p>
        </div>
      </>}
      {activeJourney && progressMode === 'character' && <div className="long-action-boundary" role="status">
        <Icon name="info" size={14} />
        <span style={{ overflowWrap: 'anywhere' }}>旅程进行中：出发 {formatJourneyTick(activeJourney.departed_tick, dayLength, yearLength)}，预计抵达 {formatJourneyTick(activeJourney.arrival_tick, dayLength, yearLength)}。</span>
      </div>}
      <label className="long-action-field long-action-duration">
        <span>{progressMode === 'character' && currentActivity === 'travel' ? '行动时间窗口' : progressMode === 'character' && currentActivity === 'study' ? '学习时间窗口' : currentActivity === 'work' ? '工作计划期限（从现在起）' : '持续时间'}</span>
        <div className={`long-action-duration-inputs ${unit === 'year' ? 'long-action-year-inputs' : ''}`}>
          <input aria-label={unit === 'year' ? '日历年数量' : '持续时间数量'} type="number" min={unit === 'year' ? 0 : 1} max={amountMaximum} step={1} value={duration} onChange={(event) => setDuration(event.target.value)} disabled={Boolean(submission) || submitting} />
          {unit === 'year' && <input aria-label="附加日历日" type="number" min={0} max={Math.max(0, yearLength - 1)} step={1} value={additionalDays} onChange={(event) => setAdditionalDays(event.target.value)} disabled={Boolean(submission) || submitting || !hasWorldCalendar} />}
          <select aria-label="持续时间单位" value={unit} onChange={(event) => setUnit(event.target.value as Unit)} disabled={Boolean(submission) || submitting}>
            <option value="second">秒</option>
            <option value="hour">小时</option>
            <option value="day" disabled={!hasWorldDayLength}>日历日{!hasWorldDayLength ? '（世界时长未提供）' : ''}</option>
            <option value="year" disabled={!hasWorldCalendar}>日历年{!hasWorldCalendar ? '（世界日历未提供）' : ''}</option>
          </select>
        </div>
        {unit === 'year' && <small className="long-action-year-hint">按本世界每年 {yearLength || '—'} 日换算；最多 600 年。{progressMode === 'character' ? '这是该角色的行动时间窗口。' : ''}</small>}
      </label>
      <div className="long-action-duration-summary">
        <span>{progressMode === 'world' ? '全世界将推进' : progressMode === 'character' && currentActivity === 'travel' ? '旅程时间窗口' : currentActivity === 'work' ? '例行工作授权期限' : '将提交'}</span>
        <strong title={validDuration ? `${durationSeconds.toLocaleString()} 秒` : undefined}>{validDuration
          ? currentActivity === 'travel' && !activeJourney && selectedTravelMode === 'itinerary' && !validItineraryPlan
            ? '请添加一段或多段连续的可见路线'
            : currentActivity === 'travel' && !activeJourney && selectedTravelMode === 'itinerary' && !travelDurationEnough && itineraryTotalTicks !== null
              ? `行程至少需要 ${formatTickDurationDetail(itineraryTotalTicks, dayLength, yearLength)}`
              : currentActivity === 'travel' && !activeJourney && selectedTravelMode === 'single' && !selectedTravelRoute
                ? '没有单段路线；请改选连续行程'
                : currentActivity === 'travel' && !travelDurationEnough && travelTicksMinimum !== null
                  ? `路线至少需要 ${formatTickDurationDetail(travelTicksMinimum, dayLength, yearLength)}`
                  : formatWorldDuration(BigInt(durationSeconds), dayLength, yearLength)
          : durationErrorMessage}</strong>
        {progressMode === 'character' && currentActivity === 'work' && validDuration && targetTickPreview !== null && <small>最晚至 {formatWorldRelativeTick(targetTickPreview, dayLength, yearLength)}；只有正式结算的班次工资计入余额。</small>}
        {progressMode === 'character' && currentActivity === 'travel' && activeJourney && <small>预计抵达 {formatJourneyTick(activeJourney.arrival_tick, dayLength, yearLength)}；本次按所选时间窗口继续推进。</small>}
        {progressMode === 'character' && currentActivity === 'travel' && !activeJourney && travelTicksMinimum !== null && <small>路线需至少 {formatTickDurationDetail(travelTicksMinimum, dayLength, yearLength)}；当前窗口为 {formatSafeWorldDuration(durationSeconds, dayLength, yearLength)}（{durationSeconds.toLocaleString()} 秒）。</small>}
        {progressMode === 'character' && currentActivity === 'travel' && !activeJourney && selectedTravelMode === 'itinerary' && itineraryTotalTicks !== null && <small>计划纯路线移动时间 {formatTickDurationDetail(itineraryTotalTicks, dayLength, yearLength)}；玩家授权窗口 {formatSafeWorldDuration(durationSeconds, dayLength, yearLength)}（{durationSeconds.toLocaleString('zh-HK')} 秒）；路线外可用余量（休息、粮水与停留）{itinerarySlackTicks === null ? '待窗口有效后计算' : formatTickDurationDetail(itinerarySlackTicks, dayLength, yearLength)}。余量不代表预计的自理或停留耗时。</small>}
        {progressMode === 'world' && validDuration && targetTickPreview !== null && tickInRange && <small>预计目标 {formatWorldRelativeTick(targetTickPreview, dayLength, yearLength)}</small>}
      </div>
      <PricePreview />
      <button className="button button-primary long-action-start" onClick={begin} disabled={!canStart}>
        {submitting ? <><Icon name="spinner" size={14} />正在提交</> : <><Icon name="arrow-right" size={14} />{progressMode === 'world' ? '开始全世界快进' : activeJourney ? '继续旅程' : currentActivity === 'travel' ? '开始旅程' : currentActivity === 'study' ? '开始学习' : currentActivity === 'work' ? '提交重复工作授权' : '开始行动'}</>}
      </button>
    </div>
  )
}
