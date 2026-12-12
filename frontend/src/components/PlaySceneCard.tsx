import { sceneContinuityDraft, sceneFollowupDraft, sceneObservationDraft, type SceneDraft } from '../sceneDraft'
import { useEffect, useId, useRef, useState } from 'react'
import type { SceneFollowup, SceneOpportunity, SceneRecordAction, WorldState } from '../api/client'
import { formatWorldDuration, formatWorldRelativeTick } from '../worldTime'
import { Icon } from './Icon'
import { SceneWorldGraph } from './SceneWorldGraph'
import { SceneStage } from './SceneStage'
import { ScenePersonCard } from './ScenePersonCard'
import { SceneLettersSection } from './SceneLettersSection'
import { SceneMacroSection } from './SceneMacroSection'
import { ScenePeopleSection } from './ScenePeopleSection'
import { ScenePlayerStatus } from './ScenePlayerStatus'
import { innerMood, innerReputation, innerUnreadNotes, macroStateView, playerStatusView, sceneAtmosphereLead } from './playSceneProjection'
import { exactTick, publicText } from './playSceneValues'
import type { PlaySceneStage } from './PlaySceneTypes'
import { playScenePortraitPositions } from './playScenePortraitPositions'
import { sceneContinuityView, sceneRevisitView, sceneTravelProgress, validSceneFollowups } from './playSceneTimeline'
import type { SceneContinuityView } from './playSceneTimeline'
import './PlaySceneCard.css'

const positions = playScenePortraitPositions
const actorStatusLabels: Record<string, string> = {
  active: '可行动', dead: '已去世', retired: '已退场', incapacitated: '失去行动能力',
}

type PlaySceneCardProps = {
  state?: WorldState
  loading: boolean
  viewError: boolean
  stage?: PlaySceneStage
  clockTick?: bigint | null
  viewKey?: string
  canPrepareAction: boolean
  canPrepareQuery: boolean
  canPlanRoute: boolean
  departureHint?: string
  onObserve: () => void
  onOpenCase: (anchorId: string, title: string) => void
  onPrepareDraft: (draft: SceneDraft) => void
  onPrepareAction: (text: string, action?: SceneRecordAction) => void
  onPlanRoute: (routeId: string) => void
  onOpenInvestigation: () => void
  onOpenJourney: () => void
  onOpenComposer: () => void
}

export function PlaySceneCard({ state, loading, viewError, stage, viewKey, clockTick, canPrepareAction, canPrepareQuery, canPlanRoute, departureHint, onObserve, onOpenCase, onPrepareDraft, onPrepareAction, onPlanRoute, onOpenInvestigation, onOpenJourney, onOpenComposer }: PlaySceneCardProps) {
  const headingId = useId()
  const layerId = useId()
  const [activeLayer, setActiveLayer] = useState<'present' | 'action' | 'memory'>('present')
  const [deferredChangeIds, setDeferredChangeIds] = useState<Set<string>>(() => new Set())
  const [expandedChangedItemIds, setExpandedChangedItemIds] = useState<Set<string>>(() => new Set())
  const [mobileExpanded, setMobileExpanded] = useState(false)
  const player = state?.player_id ? state.entities[state.player_id] : undefined
  const currentPlace = player?.location_id ? state?.entities[player.location_id] : undefined
  const traveling = Boolean(state?.own_active_travel?.status === 'in_transit')
  const place = !traveling && (currentPlace?.kind === 'place' || currentPlace?.kind === 'location') ? currentPlace : undefined
  const cast = place ? Object.values(state?.entities ?? {}).filter((entity) => (
    (entity.kind === 'character' || entity.kind === 'person') && entity.id !== player?.id
    && entity.location_id === place.id && entity.status !== 'dead' && entity.status !== 'retired'
  )) : []
  const presentPeople = new Map(cast.map((person) => [person.id, person]))
  const followups = place ? validSceneFollowups(state?.scene_followups).filter((followup) => presentPeople.get(followup.person_id)?.status === 'active') : []
  const opportunities = state?.scene_opportunities ?? []
  const localObservations = place ? state?.local_ambient_observations ?? [] : []
  const anchors = place ? state?.available_case_anchors ?? [] : []
  const goals = (state?.goals ?? []).filter(isCurrentGoal)
  const caseFiles = state?.case_files ?? []
  const placeName = place?.name?.trim() || '未命名地点'
  const localTags = Object.values(state?.entities ?? {}).flatMap(entity => {
    if (entity.id !== player?.id && (!place || (entity.id !== place.id && entity.location_id !== place.id))) return []
    const component = entity.components?.open_state_tags as { tags?: unknown } | undefined
    const tags = Array.isArray(component?.tags) ? component.tags.filter((tag): tag is string => typeof tag === 'string') : []
    return tags.length ? [{ id: entity.id, name: entity.name, tags }] : []
  })
  const knowledgeLabels: Record<string, string> = { observation: '亲眼所见', memory: '记忆', fact: '已知事实', claim: '陈述', belief: '个人判断', rumor: '传闻' }
  const recollections = (state?.knowledge ?? []).filter(k => k.summary || k.claim).slice(-8).reverse()
  const description = publicText(place?.components?.public_description)
  const playerMood = innerMood(player)
  const playerReputation = innerReputation(player)
  const playerUnreadNotes = innerUnreadNotes(player)
  const privateLetters = (state?.own_private_letters ?? []).filter(letter =>
    letter.recipient_id !== player?.id || letter.delivery_status === 'delivered'
    || (letter.delivery_status === 'available_for_pickup' && letter.can_pickup)
  )
  const playerStatus = playerStatusView(player, state)
  const macro = place ? macroStateView(place.components?.macro_state) : undefined
  const openingLead = place && macro ? sceneAtmosphereLead(placeName, macro) : ''
  const currentStage = place && stage?.placeId === place.id ? stage : undefined
  const stageHasPresentPortrait = currentStage?.portraits?.some((portrait) => (
    portrait.entityId === player?.id || cast.some((person) => person.id === portrait.entityId)
  ))
  const stageWithPresentPeople = stageHasPresentPortrait
    ? currentStage
    : place && cast.length > 0
      ? {
          ...currentStage,
          placeId: place.id,
          portraits: cast.slice(0, positions.length).map((person, index) => ({
            entityId: person.id,
            position: positions[index],
          })),
        }
      : currentStage
  const byId = new Map([...(player && place ? [player] : []), ...cast].map((person) => [person.id, person]))
  const outgoingRelations = new Map((state?.relations ?? []).filter((relation) => relation.from_id === player?.id).map((relation) => [relation.to_id, relation]))
  const available = !loading && !viewError
  const sceneName = available && place ? placeName : available && traveling ? '旅途中' : '当前场景'
  const daySeconds = state?.calendar?.day_seconds ?? 0
  const currentTick = clockTick ?? null
  const lastView = useRef<{key: string; tick: bigint} | null>(null)
  const [absence, setAbsence] = useState<{key: string; from: bigint; to: bigint} | null>(null)
  useEffect(() => {
    if (!available || !viewKey || currentTick === null || daySeconds <= 0) return
    const last = lastView.current
    if (last?.key === viewKey && currentTick - last.tick >= BigInt(daySeconds)) {
      setAbsence({key:viewKey, from:last.tick, to:currentTick})
    } else if (last?.key !== viewKey || currentTick < last.tick) {
      setAbsence(null)
    }
    lastView.current = {key:viewKey, tick:currentTick}
  }, [available, viewKey, currentTick, daySeconds])
  const duringAbsence = absence && absence.key === viewKey ? (state?.knowledge ?? []).filter(record => {
    const tick = exactTick(record.received_tick)
    return tick !== null && tick > absence.from && tick <= absence.to && (record.summary || record.claim)
  }).slice(-5).reverse() : []
  const yearDays = state?.calendar?.year_days ?? 0
  const formatDate = (value: unknown) => {
    const tick = exactTick(value)
    return tick === null ? undefined : formatWorldRelativeTick(tick, daySeconds, yearDays)
  }
  const destination = traveling && state?.own_active_travel
    ? state.entities[state.own_active_travel.to_place_id]?.name
    : undefined
  const revisit = available ? sceneRevisitView(state?.scene_revisit) : null
  const continuity = available && place ? sceneContinuityView(state?.scene_continuity, place.id) : null
  const returnWindow = continuity?.returnWindow ?? (revisit
    ? { departureTick: revisit.departed_tick, arrivalTick: revisit.returned_tick }
    : undefined)
  const revisitObservations: SceneContinuityView['sinceReturn'] = continuity?.sinceReturn.length
    ? continuity.sinceReturn
    : revisit?.observations.map((observation) => ({ id: observation.id, title: observation.title })) ?? []
  const returnObservationIds = new Set(revisitObservations.map((observation) => observation.id))
  const currentObservations = localObservations.filter((observation) => !returnObservationIds.has(observation.id))
  const publicChanges = continuity?.comparison?.changes ?? []
  const continuingMatters = continuity?.continuingMatters.filter((matter) => (
    matter.kind !== 'public_opportunity' || !opportunities.some((opportunity) => opportunity.title === matter.title)
  )) ?? []
  const comparison = continuity?.comparison
  const visiblePublicChanges = publicChanges.filter((change) => !deferredChangeIds.has(change.id))
  const deferredPublicChangeCount = publicChanges.length - visiblePublicChanges.length
  const hasComparisonChanges = Boolean(comparison && (
    comparison.newlyVisiblePeople.length || comparison.noLongerVisiblePeople.length
    || comparison.newlyVisibleItems.length || comparison.noLongerVisibleItems.length || comparison.changes.length
    || Object.values(comparison.omittedCounts).some((count) => count > 0)
  ))
  const unreadLetters = privateLetters.filter((letter) => letter.recipient_id === player?.id
    && (letter.delivery_status === 'available_for_pickup' || (letter.delivery_status === 'delivered' && letter.read_tick == null))).length
  const memoryCount = revisitObservations.length + (continuity?.previousVisit ? 1 : 0)
    + duringAbsence.length + recollections.length + playerUnreadNotes.length + privateLetters.length
    + (hasComparisonChanges ? 1 : 0) + localTags.length + (macro ? 1 : 0)
  const hasMemory = memoryCount > 0 || Boolean(returnWindow)
  const actionCount = opportunities.length + continuingMatters.length + anchors.length + goals.length
  const currentTravel = traveling ? state?.own_active_travel : undefined
  const travelProgress = currentTravel ? sceneTravelProgress(currentTravel.departed_tick, currentTravel.arrival_tick, currentTick) : null

  return <aside id="play-current-scene" tabIndex={-1} className="play-scene-card" aria-labelledby={headingId} data-mobile-expanded={mobileExpanded}>
    <div className="play-scene-hero">
      <SceneStage stage={available ? stageWithPresentPeople : undefined} people={byId} />
      <div className="play-scene-hero-caption">
        {available && (place || traveling) && <span className="play-scene-location-label"><Icon name="pin" size={13} />{traveling ? '当前位置' : '当前场景'}</span>}
        <div className="play-scene-caption-row"><h2 id={headingId}>{sceneName}</h2><button type="button" className="play-scene-mobile-expand" aria-expanded={mobileExpanded} aria-controls={`${layerId}-context`} onClick={() => setMobileExpanded((expanded) => !expanded)}>{mobileExpanded ? '收起现场' : '展开现场'}</button></div>
      </div>
    </div>
    <div className="play-scene-context" id={`${layerId}-context`}>
      {loading && <p className="play-scene-empty" role="status">正在读取角色可见的场景…</p>}
      {!loading && viewError && <p className="play-scene-empty" role="status">当前分支的场景暂时无法读取。</p>}
      {available && !place && !traveling && <p className="play-scene-empty">当前位置尚未出现在角色视角中。</p>}
      {available && player && <div className="play-scene-player">
        <Icon name="user" size={16} />
        <span>扮演 <strong>{player.name?.trim() || '未命名人物'}</strong></span>
        {playerMood && <small className="play-scene-mood">心境 · {playerMood}</small>}
        {playerReputation.length > 0 && <small className="play-scene-mood">口碑 · {playerReputation.join(' / ')}</small>}
        <small>{actorStatusLabels[player.status ?? ''] ?? '状态未知'}</small>
      </div>}
      {available && player && <div className="play-scene-layer-nav" role="group" aria-label="场景层">
        {([
          ['present', '此刻', cast.length + currentObservations.length],
          ['action', '行动', actionCount],
          ['memory', '记忆', memoryCount],
        ] as const).map(([layer, label, count]) => <button key={layer} type="button" aria-pressed={activeLayer === layer}
          aria-controls={`${layerId}-${layer}`} onClick={() => setActiveLayer(layer)}>
          <span>{label}</span>{count > 0 && <small>{count}</small>}
        </button>)}
      </div>}
      {available && player && <div className="play-scene-layer-input">
        <button type="button" className="play-scene-observe" onClick={onOpenComposer}><Icon name="edit" size={15} />自由输入</button>
        <small>可输入问题或角色台词，编辑后再决定是否发送。</small>
      </div>}
      <section id={`${layerId}-present`} className="play-scene-layer-panel" aria-label="此刻现场" hidden={activeLayer !== 'present'}>
      {available && player && <section className="play-scene-section play-scene-return" aria-label="当前现场速览">
        <div className="play-scene-layer-label"><strong>此刻</strong>{formatDate(currentTick) && <time>{formatDate(currentTick)}</time>}</div>
        <ScenePeopleSection peopleCount={cast.length} followupCount={followups.length} traveling={traveling}
          people={cast.length ? <SceneList label="人物" items={cast} render={(person) => <ScenePersonCard key={person.id} person={person}
            relation={outgoingRelations.get(person.id)} state={state} formatDate={formatDate}
            canTalk={canPrepareAction} onPrepareDraft={onPrepareDraft} />} /> : null}
          followups={followups.length ? <SceneList label="事项" items={followups} render={(followup) => <SceneFollowupCard key={followup.id}
            followup={followup} formatDate={formatDate} canPrepare={canPrepareAction} onPrepareDraft={onPrepareDraft} />} /> : null} />
        {(returnWindow || revisitObservations.length > 0) && <button type="button" className="play-scene-revisit-summary"
          onClick={() => setActiveLayer('memory')} aria-controls={`${layerId}-memory`}>
          <Icon name="book" size={15} /><strong>回访记录</strong>
          {returnWindow && <small>离开 {formatDate(returnWindow.departureTick)} · 返回 {formatDate(returnWindow.arrivalTick)}</small>}
          {revisitObservations.length > 0 && <small>{revisitObservations.length} 项回来后可见的记录</small>}
          <span>查看记忆 <Icon name="arrow-right" size={14} /></span>
        </button>}
        {privateLetters.length > 0 && <button type="button" className="play-scene-revisit-summary play-scene-letter-entry"
          onClick={() => setActiveLayer('memory')} aria-controls={`${layerId}-memory`}>
          <Icon name="message" size={15} /><strong>来信与字条</strong>
          <small>{unreadLetters > 0 ? `${unreadLetters} 封来信待领取或阅读` : `${privateLetters.length} 条通信记录`}</small>
          <span>打开信件 <Icon name="arrow-right" size={14} /></span>
        </button>}
      </section>}
      {available && playerStatus && <ScenePlayerStatus playerStatus={playerStatus} />}
      {available && traveling && <div className="play-scene-travel">
        {destination && <strong>前往{destination}</strong>}
        <p className="play-scene-empty">预计抵达 {formatDate(state?.own_active_travel?.arrival_tick) ?? '时间待确认'}</p>
        {travelProgress && <div className="play-scene-travel-progress">
          <div><span>已行进</span><strong>{formatWorldDuration(travelProgress.elapsed, daySeconds, yearDays)} / {formatWorldDuration(travelProgress.total, daySeconds, yearDays)}</strong></div>
          <progress max={100} value={travelProgress.percent} aria-label={`行程已推进 ${Math.round(travelProgress.percent)}%`} />
          <small>{travelProgress.remaining > 0n
            ? `约余 ${formatWorldDuration(travelProgress.remaining, daySeconds, yearDays)}；按已提交的世界时间计算。`
            : '已到预计抵达时刻，等待旅程状态更新。'}</small>
        </div>}
        <button type="button" className="play-scene-observe" onClick={onOpenJourney}><Icon name="clock" size={16} />查看进度与暂停原因<Icon name="arrow-right" size={15} /></button>
      </div>}
      {available && player && <div className="play-scene-entry">
        <button type="button" className="play-scene-observe" disabled={!canPrepareQuery} onClick={onObserve}><Icon name="eye" size={16} />观察周围</button>
        <button type="button" className="play-scene-observe" onClick={onOpenComposer}><Icon name="message" size={16} />前往对话</button>
      </div>}
      <div className="play-scene-detail">
          {available && description && <p className="play-scene-description">{description}</p>}
          {available && openingLead && <p className="play-scene-description" aria-label="此刻印象"><strong>此刻印象</strong> · {openingLead}</p>}
          {available && currentObservations.length > 0 && <section className="play-scene-section" aria-label="此刻可见的变化">
            <h3><Icon name="eye" size={16} />此刻可见的变化</h3>
            <SceneList label="变化" items={currentObservations} render={(item) => (
              <article key={item.id} className="play-scene-opportunity play-scene-observation">
                <div className="play-scene-opportunity-title"><strong>{item.title}</strong></div>
                <p>{item.description}</p>
                <button type="button" className="play-scene-observation-ask" disabled={!canPrepareQuery}
                  onClick={() => onPrepareDraft(sceneObservationDraft(item))}>问问这项变化</button>
              </article>
            )} />
          </section>}
      </div>
      </section>
      <div className="play-scene-detail">
        <section id={`${layerId}-memory`} className="play-scene-layer-panel" aria-label="记忆与变化" hidden={activeLayer !== 'memory'}>
        {available && player && <SceneLettersSection player={player} notes={playerUnreadNotes} letters={privateLetters}
          formatDate={formatDate} canPrepareAction={canPrepareAction} onPrepareAction={onPrepareAction} />}
        {(returnWindow || revisitObservations.length > 0) && <div className="play-scene-revisit" aria-label="此次回访">
          {returnWindow && <div className="play-scene-revisit-period"><strong>回到这里</strong><span>离开 {formatDate(returnWindow.departureTick)} · 返回 {formatDate(returnWindow.arrivalTick)}</span></div>}
          {revisitObservations.length > 0 && <div className="play-scene-revisit-observations">
            <strong>回来后仍能看到</strong>
            <ul>{revisitObservations.map((observation) => <li key={observation.id}>
              <span>{observation.title}</span>
              {observation.description && <small>{observation.description}</small>}
              {observation.observedTick && <small>{formatDate(observation.observedTick)}</small>}
              <button type="button" className="play-scene-observation-ask" disabled={!canPrepareQuery}
                onClick={() => onPrepareDraft(sceneObservationDraft(observation))}>问问这项变化</button>
            </li>)}</ul>
          </div>}
        </div>}
        {available && (continuity?.previousVisit || returnWindow || hasComparisonChanges || duringAbsence.length > 0 || recollections.length > 0 || localTags.length > 0) && <section className="play-scene-section play-scene-memory" aria-label="记忆与变化">
          <h3><Icon name="book" size={16} />记得与变化</h3>
          {continuity?.previousVisit && <p className="play-scene-memory-period">上次停留：{formatDate(continuity.previousVisit.arrivalTick)} – {formatDate(continuity.previousVisit.departureTick)}</p>}
          {hasComparisonChanges && comparison && <div className="play-scene-comparison" aria-label="角色视角中的现场差异">
            <div className="play-scene-comparison-heading"><strong>现场可见差异</strong><small>{formatDate(comparison.asOfTick)} → {formatDate(comparison.currentTick)}</small></div>
            {visiblePublicChanges.length > 0 && <section className="play-scene-public-changes" aria-label="公开变化">
              <strong>公开变化 · 尚未判断原因</strong>
              {visiblePublicChanges.map((change) => {
                const entity = state?.entities[change.id]
                const presentPerson = (entity?.kind === 'person' || entity?.kind === 'character')
                  && entity.status === 'active' && entity.location_id === place?.id
                const presentItem = entity?.kind === 'item' && entity.status === 'active' && entity.location_id === place?.id
                const itemDescription = presentItem && typeof entity.components?.public_description === 'string'
                  ? entity.components.public_description.trim() : ''
                const itemExpanded = expandedChangedItemIds.has(change.id)
                return <article key={change.id}>
                  <span><b>{change.name}</b> · {change.description}</span>
                  <div className="play-scene-public-change-actions">
                    {presentPerson && <button type="button" className="play-scene-observation-ask" disabled={!canPrepareAction}
                      onClick={() => onPrepareDraft({
                        mode: 'roleplay', text: `我问「${change.name}」：这项公开变化，你愿意告诉我你亲自知道的情况吗？`,
                        source: { kind: 'continuity', id: change.id }, dialogueTargetId: change.id,
                        dialogueContext: { kind: 'continuity', id: change.id },
                      })}>询问当事人</button>}
                    <button type="button" className="play-scene-observation-ask" disabled={!canPrepareQuery}
                      onClick={() => onPrepareDraft({ mode: 'ask_gm', text: `我回到这里后注意到「${change.name}」：${change.description} 根据我目前知道的情况，这项变化何时发生、有什么来历？`, source: { kind: 'continuity', id: change.id } })}>询问来历</button>
                    {presentItem && <button type="button" className="play-scene-observation-ask" aria-expanded={itemExpanded}
                      onClick={() => setExpandedChangedItemIds((current) => {
                        const next = new Set(current)
                        if (next.has(change.id)) next.delete(change.id)
                        else next.add(change.id)
                        return next
                      })}>{itemExpanded ? '收起当前物件' : '查看当前物件'}</button>}
                    <button type="button" className="play-scene-observation-ask" onClick={() => setDeferredChangeIds((current) => new Set(current).add(change.id))}>稍后再看</button>
                  </div>
                  {presentItem && itemExpanded && <p className="play-scene-changed-item-view"><strong>{change.name}</strong> · {itemDescription || '当前角色视角没有更多公开描述。'}</p>}
                </article>
              })}
            </section>}
            {deferredPublicChangeCount > 0 && <button type="button" className="play-scene-observation-ask play-scene-deferred-changes"
              onClick={() => setDeferredChangeIds(new Set())}>稍后再看 · 恢复 {deferredPublicChangeCount} 条</button>}
            <div className="play-scene-comparison-groups">
              {(comparison.newlyVisiblePeople.length > 0 || comparison.newlyVisibleItems.length > 0) && <section>
                <strong>现在可见</strong>
                {comparison.newlyVisiblePeople.length > 0 && <p><span>人物</span>{comparison.newlyVisiblePeople.map((person) => person.name).join('、')}</p>}
                {comparison.newlyVisibleItems.length > 0 && <p><span>物件</span>{comparison.newlyVisibleItems.map((item) => item.name).join('、')}</p>}
              </section>}
              {(comparison.noLongerVisiblePeople.length > 0 || comparison.noLongerVisibleItems.length > 0) && <section>
                <strong>上次离开前可见</strong>
                {comparison.noLongerVisiblePeople.length > 0 && <p><span>人物</span>{comparison.noLongerVisiblePeople.map((person) => person.name).join('、')}</p>}
                {comparison.noLongerVisibleItems.length > 0 && <p><span>物件</span>{comparison.noLongerVisibleItems.map((item) => item.name).join('、')}</p>}
              </section>}
            </div>
            {Object.entries(comparison.omittedCounts).map(([key, count]) => count > 0 ? <p key={key} className="play-scene-comparison-omitted">
              另有 {count} 条{({
                newly_visible_people: '新出现人物', no_longer_visible_people: '上次见到的人物',
                newly_visible_items: '新出现物件', no_longer_visible_items: '上次见到的物件',
                changes: '其他公开',
              } as const)[key as keyof typeof comparison.omittedCounts]}变化未列出。
            </p> : null)}
          </div>}
          {available && duringAbsence.length > 0 && <div className="play-scene-memory-list" aria-label="这段时间获知的事">
            <strong>这段时间获知的事</strong>
            {duringAbsence.map(record => <p key={record.id}><small>{formatDate(record.received_tick)} · {knowledgeLabels[record.kind ?? ''] ?? '所知'}</small> {record.summary || record.claim}</p>)}
          </div>}
          {available && localTags.length > 0 && <details><summary>已知的现场变化</summary>
            {localTags.map(item => <p key={item.id}><strong>{item.name}</strong> · {item.tags.join('、')}</p>)}
          </details>}
          {available && recollections.length > 0 && <details><summary>角色最近获知的事</summary>
            {recollections.map(k => <p key={k.id}><small>{knowledgeLabels[k.kind ?? ''] ?? '所知'} · {formatDate(k.received_tick)}</small> {k.summary || k.claim}</p>)}
          </details>}
        </section>}
        {available && place && macro && <SceneMacroSection macro={macro} formatDate={formatDate} />}
        {!hasMemory && <p className="play-scene-empty">目前没有可回顾的记忆或回访记录。</p>}
        </section>
        <section id={`${layerId}-action`} className="play-scene-layer-panel" aria-label="行动与去处" hidden={activeLayer !== 'action'}>
        {available && player && <section className="play-scene-section play-scene-opportunities" aria-label="行动与去处">
          <h3><Icon name="compass" size={16} />行动与去处</h3>
          {opportunities.length > 0 && <SceneList label="机会" items={opportunities} render={(opportunity) => (
            <OpportunityCard key={opportunity.opportunity_id} opportunity={opportunity} formatDate={formatDate}
              canPrepareAction={canPrepareAction} canPrepareQuery={canPrepareQuery} onPrepareDraft={onPrepareDraft} />
          )} />}
          {continuingMatters.length > 0 && <section className="play-scene-continuity" aria-label="仍在继续的事">
            <strong>仍在继续</strong>
            <SceneList label="事项" items={continuingMatters} render={(matter) => {
              const draft = sceneContinuityDraft(matter)
              const updatedDate = formatDate(matter.updated_tick)
              return <article className="play-scene-opportunity play-scene-continuing-matter" key={`${matter.kind}:${matter.id}`}>
                <div className="play-scene-opportunity-title"><Icon name="timeline" size={14} /><strong>{matter.title}</strong></div>
                <p>{matter.summary}</p>
                {matter.people && matter.people.length > 0 && <small>相关人物 · {matter.people.map((person) => person.name).join('、')}</small>}
                {updatedDate && <small>你获知于 {updatedDate}</small>}
                <button type="button" className="play-scene-observe" disabled={draft.mode === 'ask_gm' ? !canPrepareQuery : !canPrepareAction}
                  onClick={() => onPrepareDraft(draft)}><Icon name="edit" size={15} />{draft.mode === 'roleplay' ? '准备交谈' : '询问这件事'}</button>
              </article>
            }} />
          </section>}
          {anchors.length > 0 && <SceneList label="调查线索" items={anchors} render={(anchor) => {
            const existing = caseFiles.find((file) => file.case_id === anchor.case_id)
            return <article key={anchor.anchor_id} className="play-scene-opportunity play-scene-clue">
              <div className="play-scene-opportunity-title"><Icon name="eye" size={14} /><strong>{anchor.title}</strong></div>
              {anchor.brief && <p>{anchor.brief}</p>}
              {existing
                ? <button type="button" className="play-scene-observe" onClick={onOpenInvestigation}>查看调查日志<Icon name="arrow-right" size={15} /></button>
                : <><button type="button" className="play-scene-observe" disabled={!canPrepareAction} onClick={() => onOpenCase(anchor.anchor_id, anchor.title)}>建立私人案卷</button>
                  <button type="button" className="play-scene-observe" disabled={!canPrepareAction} onClick={() => onPrepareDraft({ mode: 'action', text: `请为线索「${anchor.title}」建立一份我的私人调查档案。`, source: { kind: 'investigation', id: anchor.anchor_id } })}>编辑调查行动<Icon name="arrow-right" size={15} /></button></>}
            </article>
          }} />}
          {opportunities.length === 0 && anchors.length === 0 && <p className="play-scene-empty">{traveling ? '途中尚无可介入的事。' : '眼前没有已知的机会。'}</p>}
          <div className="play-scene-quick-actions">
            <button type="button" className="play-scene-observe" disabled={!canPrepareQuery} onClick={() => onPrepareDraft({ mode: 'ask_gm', text: '从我的角色视角，看看此刻周围有什么值得留意的？' })}>
              <Icon name="eye" size={16} />向 GM 自由提问
            </button>
            {!traveling && <button type="button" className="play-scene-observe" onClick={onOpenJourney}><Icon name="clock" size={16} />时间推进与暂停</button>}
          </div>
        </section>}
        {available && place && <div className="play-scene-local">
          <SceneWorldGraph state={state} loading={loading} viewError={viewError} canPlanRoute={canPlanRoute}
            departureHint={departureHint} onPlanRoute={onPlanRoute} />
        </div>}
        {available && player && <section className="play-scene-section" aria-label="已知目标">
          <h3><Icon name="crosshair" size={16} />已知目标</h3>
          {goals.length ? <SceneList label="目标" items={goals} render={(goal) => {
            const deadline = formatDate(goal.deadline)
            return <article className="play-scene-goal" key={goal.id}>
              <strong>{goal.title}</strong>
              {goal.description && <p>{goal.description}</p>}
              {deadline && <small>期限 {deadline}</small>}
              <button type="button" className="play-scene-observe" disabled={!canPrepareQuery} onClick={() => onPrepareDraft({ mode: 'ask_gm', text: `根据我已掌握的情况，我可以怎样推进目标「${goal.title}」？` })}>询问进展</button>
            </article>
          }} /> : <p className="play-scene-empty">目前没有进行中的个人目标。</p>}
        </section>}
        </section>
      </div>
    </div>
  </aside>
}

function SceneList<T>({ label, items, render }: { label: string; items: readonly T[]; render: (item: T, index: number) => React.ReactNode }) {
  const previewCount = 2
  return <div className="play-scene-list">
    {items.slice(0, previewCount).map(render)}
    {items.length > previewCount && <details className="play-scene-more">
      <summary>其余{items.length - previewCount}个{label}</summary>
      <div className="play-scene-list">{items.slice(previewCount).map(render)}</div>
    </details>}
  </div>
}

function SceneFollowupCard({ followup, formatDate, canPrepare, onPrepareDraft }: {
  followup: SceneFollowup
  formatDate: (value: unknown) => string | undefined
  canPrepare: boolean
  onPrepareDraft: (draft: SceneDraft) => void
}) {
  const date = formatDate(followup.tick)
  return <article className="play-scene-followup">
    <div className="play-scene-followup-meta">
      <strong>{followup.person_name || '在场人物'}</strong>
      {followup.source_label && <span>来源 · {followup.source_label}</span>}
      {date && <small>{date}</small>}
    </div>
    <p>{briefSceneText(followup.summary)}</p>
    <button type="button" className="play-scene-observe" disabled={!canPrepare}
      onClick={() => onPrepareDraft(sceneFollowupDraft(followup))}>
      <Icon name="edit" size={15} />准备追问
    </button>
  </article>
}

function briefSceneText(text: string, limit = 48): string {
  const characters = Array.from(text.trim())
  return characters.length > limit ? `${characters.slice(0, limit).join('')}…` : characters.join('')
}

function OpportunityCard({ opportunity, formatDate, canPrepareAction, canPrepareQuery, onPrepareDraft }: {
  opportunity: SceneOpportunity
  formatDate: (value: unknown) => string | undefined
  canPrepareAction: boolean
  canPrepareQuery: boolean
  onPrepareDraft: (draft: SceneDraft) => void
}) {
  const deadline = formatDate(opportunity.deadline_tick)
  const draft: SceneDraft = opportunity.draft ?? { mode: 'ask_gm', text: `根据我已知的情况，关于「${opportunity.title}」，眼下有哪些可行做法？` }
  const actionLabel = { ask_gm: '准备询问', roleplay: '准备交谈', action: '准备行动' }[draft.mode]
  return <article className="play-scene-opportunity">
    <div className="play-scene-opportunity-title"><Icon name="spark" size={15} /><strong>{opportunity.title}</strong></div>
    {opportunity.detail && <p>{opportunity.detail}</p>}
    <dl>
      {opportunity.contact_name && <div><dt>联系</dt><dd>{opportunity.contact_name}</dd></div>}
      {opportunity.place_name && <div><dt>地点</dt><dd>{opportunity.place_name}</dd></div>}
      {deadline && <div><dt>期限</dt><dd>{deadline}</dd></div>}
      <div><dt>代价</dt><dd>{opportunity.known_cost ?? '尚未得知'}</dd></div>
      {opportunity.possible_impact && <div><dt>可能影响</dt><dd>{opportunity.possible_impact}</dd></div>}
    </dl>
    <button type="button" className="play-scene-observe" disabled={draft.mode === 'ask_gm' ? !canPrepareQuery : !canPrepareAction}
      onClick={() => onPrepareDraft({ ...draft, source: { kind: 'opportunity', id: opportunity.opportunity_id } })}><Icon name="edit" size={15} />{actionLabel}<Icon name="arrow-right" size={15} /></button>
  </article>
}

type CurrentGoal = { id: string; title: string; description?: string; deadline?: string | number | null }

function isCurrentGoal(value: unknown): value is CurrentGoal {
  if (!value || typeof value !== 'object') return false
  const goal = value as Partial<CurrentGoal & { status: string }>
  return typeof goal.id === 'string' && typeof goal.title === 'string'
    && (goal.status === 'active' || goal.status === 'paused')
    && (goal.description === undefined || typeof goal.description === 'string')
}

export type { PlaySceneStage, PlayScenePortrait, PlayScenePortraitEmotion, PlayScenePortraitPosition } from './PlaySceneTypes'
export type { MacroStateView, PlayerStatusView } from './playSceneProjection'
