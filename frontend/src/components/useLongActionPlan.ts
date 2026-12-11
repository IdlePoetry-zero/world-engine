import { useImperativeHandle, useMemo, useState } from 'react'
import { useLongActionDurationForm } from './useLongActionDurationForm'
import {
  type Activity, type CommitmentConflictPreference, type TravelPlanMode, type ProgressRequest,
  type LongActionProps,
} from './longActionTypes'
import {
  isStructuralItineraryPause, isOwnStudySkill, isItineraryRouteOption, isSchedulableWorkAssignment,
  isExactNonNegativeDecimal, isExactPositiveDecimal, compareExactDecimals, isPurchaseTargetOffer,
  safeIntegerText, parsePositiveTravelTicks, parseStudySafetyThreshold,
} from './longActionValues'
import { type LongActionJobs } from './useLongActionJobs'

export function useLongActionPlan(props: LongActionProps, status: LongActionJobs) {
  const {
    branchId, currentTick, stateVersion, daySeconds, yearDays, travelOptions, travelDraftControls,
    itineraryRouteOptions, ownActiveTravel, currentPlaceId, ownStudySkills, ownWorkAssignments,
    marketOffers, marketCurrency, actorId, profile, profileLoading, profileError, disabled,
  } = props
  const {
    scopeKey, submission, submitting, jobsLoading, jobsError, blockingJobs, activeJob, submit,
  } = status
  const actorKey = actorId ?? ''

  const [activitySelection, setActivitySelection] = useState<{ actorKey: string; activity: Activity } | null>(null)
  const [travelRouteSelection, setTravelRouteSelection] = useState<{ key: string; routeId: string } | null>(null)
  const [travelPlanSelection, setTravelPlanSelection] = useState<{ key: string; mode: TravelPlanMode } | null>(null)
  const [travelItinerarySelection, setTravelItinerarySelection] = useState<{ key: string; routeIds: string[]; autoCare: boolean } | null>(null)
  const [studySkillSelection, setStudySkillSelection] = useState<{ actorKey: string; skillId: string } | null>(null)
  const [studySafetyThresholdDraft, setStudySafetyThresholdDraft] = useState<{ actorKey: string; value: string } | null>(null)
  const [commitmentConflictPreference, setCommitmentConflictPreference] = useState<CommitmentConflictPreference>('remind')
  const [workAssignmentSelection, setWorkAssignmentSelection] = useState<{ key: string; assignmentId: string } | null>(null)
  const [workScheduleDraft, setWorkScheduleDraft] = useState<{ key: string; firstShiftTick: string; repeatEveryDays: string; balanceTarget: string; purchaseTargetListingId: string; purchaseTargetQuantity: string } | null>(null)
  const [progressMode, setProgressMode] = useState<'character' | 'world'>('character')
  const [confirmedWorldAdvanceKey, setConfirmedWorldAdvanceKey] = useState('')
  const durationForm = useLongActionDurationForm(currentTick, daySeconds, yearDays)
  const { duration, setDuration, additionalDays, setAdditionalDays, unit, setUnit,
    amountMaximum, hasWorldDayLength, hasWorldCalendar,
    dayLength, yearLength, hasSafeDuration, baseTick, targetTickPreview, tickInRange,
    durationSeconds, validDuration, durationErrorMessage } = durationForm

  const activeJourney = ownActiveTravel?.status === 'in_transit' ? ownActiveTravel : null
  const availableStudySkills = useMemo(
    () => Array.isArray(ownStudySkills) ? ownStudySkills.filter(isOwnStudySkill) : [],
    [ownStudySkills],
  )
  const availableWorkAssignments = useMemo(
    () => Array.isArray(ownWorkAssignments) ? ownWorkAssignments.filter(isSchedulableWorkAssignment) : [],
    [ownWorkAssignments],
  )
  const activity = activitySelection?.actorKey === actorKey ? activitySelection.activity : 'wait'
  const selectedStudySkillId = studySkillSelection?.actorKey === actorKey ? studySkillSelection.skillId : ''
  const selectedStudySkill = availableStudySkills.find((skill) => skill.skill_id === selectedStudySkillId)
    ?? availableStudySkills[0]
    ?? null
  const studySafetyThresholdText = studySafetyThresholdDraft?.actorKey === actorKey
    ? studySafetyThresholdDraft.value
    : ''
  const studySafetyThreshold = parseStudySafetyThreshold(studySafetyThresholdText)
  const studySafetyThresholdValid = studySafetyThresholdText.trim() === '' || studySafetyThreshold !== null
  const localTravelOptions = Array.isArray(travelOptions)
    ? travelOptions.filter((option) => Boolean(option.route_id) && parsePositiveTravelTicks(option.travel_ticks) !== null)
    : []
  const travelPlanKey = `${scopeKey}:${actorKey}:${currentPlaceId ?? ''}`
  const selectedTravelRoute = !travelRouteSelection
    ? localTravelOptions[0] ?? null
    : localTravelOptions.find((option) => travelRouteSelection.key === travelPlanKey && option.route_id === travelRouteSelection.routeId) ?? null
  const unavailableSelectedRoute = Boolean(travelRouteSelection && !selectedTravelRoute)
  const localItineraryRouteOptions = useMemo(() => {
    const validOptions = Array.isArray(itineraryRouteOptions) ? itineraryRouteOptions.filter(isItineraryRouteOption) : []
    const counts = new Map<string, number>()
    validOptions.forEach((option) => counts.set(option.route_id, (counts.get(option.route_id) ?? 0) + 1))
    return validOptions.filter((option) => counts.get(option.route_id) === 1)
  }, [itineraryRouteOptions])
  const hasItineraryStartOptions = Boolean(currentPlaceId)
    && localItineraryRouteOptions.some((option) => option.from_place_id === currentPlaceId)
  const selectedTravelMode: TravelPlanMode = !activeJourney && travelPlanSelection?.key === travelPlanKey
    ? travelPlanSelection.mode
    : 'single'
  const selectedItineraryRouteIds = travelItinerarySelection?.key === travelPlanKey
    ? travelItinerarySelection.routeIds
    : []
  const selectedItineraryAutoCare = travelItinerarySelection?.key === travelPlanKey
    ? travelItinerarySelection.autoCare
    : false
  const itineraryRouteById = new Map(localItineraryRouteOptions.map((option) => [option.route_id, option]))
  const selectedItineraryRoutes = selectedItineraryRouteIds.flatMap((routeId) => {
    const option = itineraryRouteById.get(routeId)
    return option ? [option] : []
  })
  const itineraryPathConnected = Boolean(currentPlaceId)
    && selectedItineraryRoutes.length > 0
    && selectedItineraryRoutes.length === selectedItineraryRouteIds.length
    && selectedItineraryRoutes.every((route, index) => route.from_place_id === (index === 0 ? currentPlaceId : selectedItineraryRoutes[index - 1].to_place_id))
  const itineraryPathValid = selectedItineraryRouteIds.length === 0
    ? Boolean(currentPlaceId)
    : itineraryPathConnected
  const itineraryNextOriginId = selectedItineraryRoutes.at(-1)?.to_place_id ?? currentPlaceId ?? ''
  const connectedItineraryOptions = !activeJourney && itineraryPathValid && itineraryNextOriginId
    ? localItineraryRouteOptions.filter((option) => option.from_place_id === itineraryNextOriginId && !selectedItineraryRouteIds.includes(option.route_id))
    : []
  const itineraryTotalTicks = itineraryPathConnected
    ? selectedItineraryRoutes.reduce<bigint | null>((total, option) => {
      const legTicks = parsePositiveTravelTicks(option.travel_ticks)
      return total === null || legTicks === null ? null : total + legTicks
    }, 0n)
    : null
  const validItineraryPlan = Boolean(currentPlaceId && itineraryPathConnected && selectedItineraryRouteIds.length > 0)
  const workDraftKey = `${scopeKey}:${actorKey}`
  const selectedWorkAssignmentId = workAssignmentSelection?.key === workDraftKey
    ? workAssignmentSelection.assignmentId
    : ''
  const selectedWorkAssignment = availableWorkAssignments.find((assignment) => assignment.assignment_id === selectedWorkAssignmentId)
    ?? availableWorkAssignments[0]
    ?? null
  const wageCurrency = selectedWorkAssignment?.work_shift.resource_id.trim() ?? ''
  const localPurchaseOffers = wageCurrency && marketCurrency === wageCurrency
    ? (marketOffers ?? []).filter(isPurchaseTargetOffer)
    : []
  const defaultFirstShiftTick = safeIntegerText(currentTick) === null ? '' : String(safeIntegerText(currentTick))
  const workScheduleValues = workScheduleDraft?.key === workDraftKey
    ? workScheduleDraft
    : { key: workDraftKey, firstShiftTick: defaultFirstShiftTick, repeatEveryDays: '', balanceTarget: '', purchaseTargetListingId: '', purchaseTargetQuantity: '' }
  const firstShiftTickNumber = safeIntegerText(workScheduleValues.firstShiftTick)
  const firstShiftTick = firstShiftTickNumber === null ? null : BigInt(firstShiftTickNumber)
  const repeatEveryDays = Number(workScheduleValues.repeatEveryDays)
  const balanceTarget = workScheduleValues.balanceTarget.trim()
  const balanceTargetValid = balanceTarget === '' || isExactNonNegativeDecimal(balanceTarget)
  const purchaseTargetListingId = workScheduleValues.purchaseTargetListingId.trim()
  const purchaseTargetQuantity = workScheduleValues.purchaseTargetQuantity.trim()
  const purchaseTargetFieldsPresent = purchaseTargetListingId !== '' || purchaseTargetQuantity !== ''
  const selectedPurchaseOffer = localPurchaseOffers.find((offer) => offer.listing_id === purchaseTargetListingId) ?? null
  const purchaseQuantityComparison = selectedPurchaseOffer !== null
    ? compareExactDecimals(purchaseTargetQuantity, selectedPurchaseOffer.minimum_quantity)
    : null
  const purchaseQuantityMeetsMinimum = purchaseQuantityComparison !== null && purchaseQuantityComparison >= 0
  const purchaseTargetError = !purchaseTargetFieldsPresent
    ? null
    : !selectedPurchaseOffer
      ? '请选择当前工资币种下仍可见的本地挂牌。'
      : !isExactPositiveDecimal(purchaseTargetQuantity)
        ? '请输入正的精确十进制商品数量。'
        : !purchaseQuantityMeetsMinimum
          ? `数量不可低于挂牌最低量 ${selectedPurchaseOffer.minimum_quantity}。`
          : null
  const conflictingWorkSavingsGoals = balanceTarget !== '' && purchaseTargetFieldsPresent
  const currentActivity: Activity = activeJourney
    ? 'travel'
    : (activity === 'travel' && localTravelOptions.length === 0 && !hasItineraryStartOptions && !unavailableSelectedRoute)
      || (activity === 'study' && selectedStudySkill === null)
      || (activity === 'work' && selectedWorkAssignment === null) ? 'wait' : activity
  const explicitReplacementItinerary = progressMode === 'character'
    && currentActivity === 'travel'
    && selectedTravelMode === 'itinerary'
    && validItineraryPlan
  const structuralItineraryPauseCount = blockingJobs.filter(isStructuralItineraryPause).length
  const otherBlockingJobCount = blockingJobs.length - structuralItineraryPauseCount
  const canReplaceStructuralItineraryPause = structuralItineraryPauseCount > 0 && otherBlockingJobCount === 0
  const canSubmitReplacementItinerary = explicitReplacementItinerary && canReplaceStructuralItineraryPause
  const activeJobBlocksStart = activeJob !== null && !canSubmitReplacementItinerary
  const travelTicksMinimum = currentActivity === 'travel' && !activeJourney && selectedTravelRoute
    && selectedTravelMode === 'single'
      ? parsePositiveTravelTicks(selectedTravelRoute.travel_ticks)
    : null
  const workFirstShiftValid = firstShiftTick !== null && baseTick !== null && targetTickPreview !== null
    && firstShiftTick >= baseTick
    && firstShiftTick + BigInt(selectedWorkAssignment?.work_shift.duration_seconds ?? 0) <= targetTickPreview
  const validWorkSchedule = Boolean(
    selectedWorkAssignment
    && Number.isSafeInteger(repeatEveryDays)
    && repeatEveryDays > 0
    && balanceTargetValid
    && purchaseTargetError === null
    && !conflictingWorkSavingsGoals
    && workFirstShiftValid,
  )
  const travelDurationEnough = progressMode !== 'character' || currentActivity !== 'travel'
    || Boolean(activeJourney)
    || (selectedTravelMode === 'itinerary'
      ? itineraryTotalTicks !== null && BigInt(hasSafeDuration ? durationSeconds : 0) >= itineraryTotalTicks
      : travelTicksMinimum !== null && BigInt(hasSafeDuration ? durationSeconds : 0) >= travelTicksMinimum)
  const itinerarySlackTicks = itineraryTotalTicks !== null && hasSafeDuration
    ? BigInt(durationSeconds) > itineraryTotalTicks
      ? BigInt(durationSeconds) - itineraryTotalTicks
      : 0n
    : null
  const worldAdvanceConfirmationKey = `${scopeKey}:${stateVersion}:${duration}:${unit}`
  const worldAdvanceConfirmed = confirmedWorldAdvanceKey === worldAdvanceConfirmationKey
  const canStart = Boolean(
    scopeKey && profile && !disabled && !profileLoading && !profileError
    && !jobsLoading && !jobsError && !activeJobBlocksStart && !submitting && !submission && validDuration && travelDurationEnough
    && (currentActivity !== 'travel' || Boolean(activeJourney) || (selectedTravelMode === 'itinerary' ? validItineraryPlan : Boolean(selectedTravelRoute)))
    && (currentActivity !== 'study' || Boolean(selectedStudySkill))
    && (currentActivity !== 'study' || studySafetyThresholdValid)
    && (currentActivity !== 'work' || validWorkSchedule),
  ) && (progressMode !== 'world' || worldAdvanceConfirmed)

  const buildRequest = (): ProgressRequest | null => {
    if (!branchId || !profile || !validDuration) return null
    const common = {
      branch_id: branchId,
      expected_state_version: stateVersion,
      duration_seconds: durationSeconds,
      profile: { speed: profile.speed, depth: profile.depth },
    }
    const commitmentPreference = durationSeconds > dayLength ? commitmentConflictPreference : undefined
    if (progressMode === 'world') return { kind: 'world_advance', body: common }
    if (currentActivity === 'travel') {
      if (activeJourney) return { kind: 'long_action', body: {
        ...common,
        activity: 'travel',
        ...(commitmentPreference ? { commitment_conflict_preference: commitmentPreference } : {}),
        route_id: activeJourney.route_id,
      } }
      if (selectedTravelMode === 'itinerary') {
        if (!validItineraryPlan) return null
        return {
          kind: 'long_action',
          body: {
            ...common,
            activity: 'travel',
            ...(commitmentPreference ? { commitment_conflict_preference: commitmentPreference } : {}),
            route_ids: selectedItineraryRouteIds,
            itinerary_auto_care: selectedItineraryAutoCare,
          },
        }
      }
      const routeId = selectedTravelRoute?.route_id
      if (!routeId) return null
      return { kind: 'long_action', body: {
        ...common,
        activity: 'travel',
        ...(commitmentPreference ? { commitment_conflict_preference: commitmentPreference } : {}),
        route_id: routeId,
      } }
    }
    if (currentActivity === 'study') {
      if (!selectedStudySkill) return null
      if (!studySafetyThresholdValid) return null
      return { kind: 'long_action', body: {
        ...common,
        activity: 'study',
        skill_id: selectedStudySkill.skill_id,
        ...(commitmentPreference ? { commitment_conflict_preference: commitmentPreference } : {}),
        ...(studySafetyThreshold !== null ? { study_stop_safety_at_or_below: studySafetyThreshold } : {}),
      } }
    }
    if (currentActivity === 'work') {
      if (!selectedWorkAssignment || firstShiftTickNumber === null || !validWorkSchedule) return null
      return {
        kind: 'long_action',
        body: {
          ...common,
          activity: 'work',
          ...(commitmentPreference ? { commitment_conflict_preference: commitmentPreference } : {}),
          work_schedule: {
            assignment_id: selectedWorkAssignment.assignment_id,
            first_shift_tick: firstShiftTickNumber,
            repeat_every_days: repeatEveryDays,
            ...(selectedPurchaseOffer && purchaseTargetFieldsPresent
              ? { purchase_target: { listing_id: selectedPurchaseOffer.listing_id, quantity: purchaseTargetQuantity } }
              : balanceTarget ? { balance_target: balanceTarget } : {}),
          },
        },
      }
    }
    return { kind: 'long_action', body: {
      ...common,
      activity: currentActivity,
      ...(commitmentPreference ? { commitment_conflict_preference: commitmentPreference } : {}),
    } }
  }

  const begin = () => {
    if (!canStart) return
    const request = buildRequest()
    if (!request) return
    void submit(request, crypto.randomUUID())
  }

  useImperativeHandle(travelDraftControls, () => ({
    prepareRoute(routeId) {
      if (disabled || !currentPlaceId || activeJourney || submission || submitting) return false
      const route = localTravelOptions.find((option) => option.route_id === routeId)
      const ticks = route ? parsePositiveTravelTicks(route.travel_ticks) : null
      if (ticks === null) return false
      setProgressMode('character')
      setActivitySelection({ actorKey, activity: 'travel' })
      setTravelPlanSelection({ key: travelPlanKey, mode: 'single' })
      setTravelRouteSelection({ key: travelPlanKey, routeId })
      if (ticks <= 31_536_000n) {
        setUnit('second')
        setDuration(String(ticks))
      } else if (hasWorldDayLength) {
        const worldDay = BigInt(dayLength)
        setUnit('day')
        setDuration(String((ticks + worldDay - 1n) / worldDay))
      } else {
        setUnit('hour')
        setDuration(String((ticks + 3_599n) / 3_600n))
      }
      return true
    },
  }))
  const openItineraryReplan = () => {
    setProgressMode('character')
    setActivitySelection({ actorKey, activity: 'travel' })
    setTravelPlanSelection({ key: travelPlanKey, mode: 'itinerary' })
    setTravelItinerarySelection({ key: travelPlanKey, routeIds: [], autoCare: false })
    window.requestAnimationFrame(() => {
      const controls = document.getElementById('long-action-controls')
      controls?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      controls?.focus({ preventScroll: true })
    })
  }

  return {
    actorKey, setActivitySelection, setTravelRouteSelection, setTravelPlanSelection,
    setTravelItinerarySelection, setStudySkillSelection, setStudySafetyThresholdDraft,
    commitmentConflictPreference, setCommitmentConflictPreference, setWorkAssignmentSelection,
    setWorkScheduleDraft, progressMode, setProgressMode, setConfirmedWorldAdvanceKey, duration, setDuration,
    additionalDays, setAdditionalDays, unit, setUnit, amountMaximum, hasWorldDayLength, hasWorldCalendar,
    dayLength, yearLength, hasSafeDuration, baseTick, targetTickPreview, tickInRange, durationSeconds,
    validDuration, durationErrorMessage, activeJourney, availableStudySkills, availableWorkAssignments,
    activity, selectedStudySkill, studySafetyThresholdText, studySafetyThresholdValid, localTravelOptions,
    travelPlanKey, selectedTravelRoute, unavailableSelectedRoute, hasItineraryStartOptions,
    selectedTravelMode, selectedItineraryRouteIds, selectedItineraryAutoCare, selectedItineraryRoutes,
    connectedItineraryOptions, itineraryTotalTicks, validItineraryPlan, workDraftKey,
    selectedWorkAssignment, wageCurrency, localPurchaseOffers, defaultFirstShiftTick, workScheduleValues,
    firstShiftTickNumber, firstShiftTick, repeatEveryDays, balanceTarget, balanceTargetValid,
    purchaseTargetListingId, purchaseTargetQuantity, selectedPurchaseOffer, purchaseTargetError,
    conflictingWorkSavingsGoals, currentActivity, structuralItineraryPauseCount, otherBlockingJobCount,
    canReplaceStructuralItineraryPause, canSubmitReplacementItinerary, travelTicksMinimum,
    workFirstShiftValid, travelDurationEnough, itinerarySlackTicks, worldAdvanceConfirmationKey,
    worldAdvanceConfirmed, canStart, begin, openItineraryReplan,
  }
}

export type LongActionPlanForm = ReturnType<typeof useLongActionPlan>
