import { sceneContinuityDraft, sceneFollowupDraft, sceneObservationDraft, scenePersonLifeQuestionDraft, type SceneDraft } from '../sceneDraft'
import { useEffect, useId, useRef, useState } from 'react'
import type { CharacterEntity, OwnPrivateLetter, RelationView, SceneContinuity, SceneFollowup, SceneOpportunity, SceneRecordAction, WorldState } from '../api/client'
import { initials } from '../utils'
import { formatWorldDuration, formatWorldRelativeTick } from '../worldTime'
import { Icon } from './Icon'
import { SceneWorldGraph } from './SceneWorldGraph'
import './PlaySceneCard.css'

export type PlayScenePortraitPosition = 'left' | 'center' | 'right'
export type PlayScenePortraitEmotion = 'calm' | 'joy' | 'concern' | 'anger' | 'surprise'

export type PlayScenePortrait = {
  entityId: string
  position: PlayScenePortraitPosition
  asset?: string
  emotion?: PlayScenePortraitEmotion
}

export type PlaySceneStage = {
  placeId: string
  background?: string
  portraits?: readonly PlayScenePortrait[]
  activeSpeakerId?: string
}

// Presentation can only select checked-in files by basename. Scene data cannot
// supply a URL, add a person to the cast, or override the player's current place.
const sceneMedia = import.meta.glob<string>('../assets/scenes/*.{avif,jpg,jpeg,png,webp}', {
  eager: true,
  import: 'default',
  query: '?url',
})

const positions = ['left', 'center', 'right'] as const
const emotionLabels: Record<PlayScenePortraitEmotion, string> = {
  calm: '平静', joy: '欣喜', concern: '担忧', anger: '生气', surprise: '惊讶',
}
const actorStatusLabels: Record<string, string> = {
  active: '可行动', dead: '已去世', retired: '已退场', incapacitated: '失去行动能力',
}
const relationLabels: Record<string, string> = {
  familiarity: '熟悉度', trust: '信任', affinity: '亲近', respect: '尊重', fear: '畏惧', resentment: '怨恨', gratitude: '感激',
}
const needLabels: Record<string, string> = {
  food: '食物', water: '饮水', rest: '休息', shelter: '住所', safety: '安全', health: '健康', social: '社交', belonging: '归属',
}
const relationTypeLabels: Record<string, string> = {
  stranger: '陌生人', acquaintance: '熟人', colleague: '同事', neighbor: '邻里', friend: '好友',
  close_friend: '挚友', romantic_interest: '暧昧对象', partner: '爱人', family: '视为家人',
  rival: '竞争对手', disliked: '看不顺眼', enemy: '仇敌',
}
const routineLabels: Record<string, string> = {
  rest: '休息', work: '工作', study: '学习', socialize: '社交',
}
const macroMetricLabels = {
  prosperity: '繁荣', order: '治安', tension: '张力', cultural_shift: '思潮变化',
} as const
const macroClockCategoryLabels: Record<string, string> = {
  economy: '经济', order_and_security: '秩序与安全', faction_power: '派系势力',
  culture_and_ideology: '文化与理念', ecology_and_anomaly: '生态与异象', infrastructure: '基础设施',
}

type MacroClockView = { id?: string; title: string; category?: string; progress: number; segments: number }
type WorldScarView = { title: string; summary: string; applied_tick?: string | number }
type WorldPulseView = { text: string; mood_hint?: string }
type LocalRumorView = { text: string; updated_tick?: string | number; carried_from_elsewhere?: boolean }
type OrgStanceView = { clockTitle?: string; org_name: string; summary: string; updated_tick?: string | number }
type UnreadNoteView = { note_id: string; sender_name: string; text: string; sent_tick?: string | number }
type SceneRevisitView = { departed_tick: string; returned_tick: string; observations: { id: string; title: string }[] }
type SceneContinuityView = {
  previousVisit?: { arrivalTick: string; departureTick: string }
  returnWindow?: { departureTick: string; arrivalTick: string }
  sinceReturn: { id: string; title: string; description?: string; observedTick?: string }[]
  comparison?: {
    asOfTick: string
    currentTick: string
    newlyVisiblePeople: { id: string; name: string }[]
    noLongerVisiblePeople: { id: string; name: string }[]
    newlyVisibleItems: { id: string; name: string }[]
    noLongerVisibleItems: { id: string; name: string }[]
  }
  continuingMatters: NonNullable<SceneContinuity['continuing_matters']>
}
type MacroStateView = {
  metrics: { label: string; value: number }[]
  clocks: MacroClockView[]
  worldScars: WorldScarView[]
  activePulses: WorldPulseView[]
  localRumors: LocalRumorView[]
  orgStances: OrgStanceView[]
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
  const [letterReplyDrafts, setLetterReplyDrafts] = useState<Record<string, string>>({})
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
  const continuingMatters = continuity?.continuingMatters.filter((matter) => (
    matter.kind !== 'public_opportunity' || !opportunities.some((opportunity) => opportunity.title === matter.title)
  )) ?? []
  const comparison = continuity?.comparison
  const hasComparisonChanges = Boolean(comparison && (
    comparison.newlyVisiblePeople.length || comparison.noLongerVisiblePeople.length
    || comparison.newlyVisibleItems.length || comparison.noLongerVisibleItems.length
  ))
  const memoryCount = revisitObservations.length + (continuity?.previousVisit ? 1 : 0)
    + duringAbsence.length + recollections.length + playerUnreadNotes.length + privateLetters.length
    + (hasComparisonChanges ? 1 : 0) + localTags.length + (macro ? 1 : 0)
  const hasMemory = memoryCount > 0 || Boolean(returnWindow)
  const actionCount = opportunities.length + continuingMatters.length + anchors.length + goals.length
  const currentTravel = traveling ? state?.own_active_travel : undefined
  const travelProgress = currentTravel ? sceneTravelProgress(currentTravel.departed_tick, currentTravel.arrival_tick, currentTick) : null

  return <aside id="play-current-scene" tabIndex={-1} className="play-scene-card" aria-labelledby={headingId}>
    <div className="play-scene-hero">
      <SceneStage stage={available ? stageWithPresentPeople : undefined} people={byId} />
      <div className="play-scene-hero-caption">
        {available && (place || traveling) && <span className="play-scene-location-label"><Icon name="pin" size={13} />{traveling ? '当前位置' : '当前场景'}</span>}
        <h2 id={headingId}>{sceneName}</h2>
      </div>
    </div>
    <div className="play-scene-context">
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
        <div className="play-scene-return-groups">
          <section className="play-scene-return-group" aria-label="在场人物">
            <h3><Icon name="users" size={16} />在场人物 <small>{cast.length}</small></h3>
            {cast.length ? <SceneList label="人物" items={cast} render={(person) => <ScenePerson key={person.id} person={person}
              relation={outgoingRelations.get(person.id)} state={state} formatDate={formatDate}
              canTalk={canPrepareAction} onPrepareDraft={onPrepareDraft} />} />
              : <p className="play-scene-empty">{traveling ? '旅途中暂时没有同场人物。' : '这里暂时没有其他可见人物。'}</p>}
          </section>
          <section className="play-scene-return-group" aria-label="可追问事项">
            <h3><Icon name="message" size={16} />可追问事项 <small>{followups.length}</small></h3>
            {followups.length ? <SceneList label="事项" items={followups} render={(followup) => <SceneFollowupCard key={followup.id}
              followup={followup} formatDate={formatDate} canPrepare={canPrepareAction} onPrepareDraft={onPrepareDraft} />} />
              : <p className="play-scene-empty">目前没有可追问事项。</p>}
          </section>
        </div>
        {(returnWindow || revisitObservations.length > 0) && <button type="button" className="play-scene-revisit-summary"
          onClick={() => setActiveLayer('memory')} aria-controls={`${layerId}-memory`}>
          <Icon name="book" size={15} /><strong>回访记录</strong>
          {returnWindow && <small>离开 {formatDate(returnWindow.departureTick)} · 返回 {formatDate(returnWindow.arrivalTick)}</small>}
          {revisitObservations.length > 0 && <small>{revisitObservations.length} 项回来后可见的记录</small>}
          <span>查看记忆 <Icon name="arrow-right" size={14} /></span>
        </button>}
      </section>}
      {available && playerStatus && <details className="play-scene-player-status">
        <summary><Icon name="activity" size={15} /><strong>当前状态</strong><small>{playerStatus.summary}</small></summary>
        <div className="play-scene-player-status-content">
          {playerStatus.health && <section aria-label="健康与伤势">
            <strong>健康</strong>{playerStatus.health.current !== undefined && playerStatus.health.maximum !== undefined && <span>{playerStatus.health.current}/{playerStatus.health.maximum}</span>}
            {playerStatus.health.injuries.map((injury, index) => <p key={`${injury.title}:${index}`}>
              伤势 · {injury.title}{injury.severity !== undefined ? ` · 程度 ${injury.severity}` : ''}
              {injury.description && <small>{injury.description}</small>}
            </p>)}
            {playerStatus.health.conditions.map((condition, index) => <p key={`${condition}:${index}`}>状况 · {condition}</p>)}
          </section>}
          {playerStatus.needs.length > 0 && <section aria-label="较紧迫的需求">
            <strong>需要留意</strong>
            {playerStatus.needs.map((need) => <p key={need.id} data-critical={need.critical}>
              {need.label} · {need.value}/100{need.critical ? ' · 已到临界值' : ' · 低于期望'}
            </p>)}
          </section>}
          {playerStatus.resources.length > 0 && <section aria-label="可支配资源">
            <strong>我的资源</strong>
            {playerStatus.resources.map((resource) => <p key={resource.id}>{resource.label} · {resource.balance}</p>)}
            {playerStatus.moreResources > 0 && <small>另有 {playerStatus.moreResources} 项</small>}
          </section>}
        </div>
      </details>}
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
        {available && playerUnreadNotes.length > 0 && <section className="play-scene-section" aria-label="留给你的字条与捎信">
          <h3><Icon name="message" size={16} />留给你的字条与捎信</h3>
          <SceneList label="留言" items={playerUnreadNotes} render={(note) => {
            const sentDate = formatDate(note.sent_tick)
            return <article key={note.note_id} className="play-scene-macro-entry">
              <strong>{note.sender_name}</strong>
              <span>{note.text}</span>
              {sentDate && <small>{sentDate}</small>}
            </article>
          }} />
        </section>}
        {available && player && privateLetters.length > 0 && <section className="play-scene-section" aria-label="私人信件">
          <h3><Icon name="message" size={16} />私人信件</h3>
          <div className="play-scene-list">
            {privateLetters.map((letter: OwnPrivateLetter) => {
              const incoming = letter.recipient_id === player.id
              const letterDate = formatDate(letter.sent_tick)
              const replyText = letterReplyDrafts[letter.letter_id] ?? ''
              return <article key={letter.letter_id} className="play-scene-macro-entry play-scene-letter">
                <strong>{incoming ? letter.sender_name : `寄给${letter.recipient_name}`}</strong>
                {letter.text && (!incoming || letter.delivery_status === 'delivered') && <span>{letter.text}</span>}
                {letterDate && <small>{letterDate}</small>}
                {incoming && letter.delivery_status === 'available_for_pickup' && letter.can_pickup && <button
                  type="button" className="play-scene-observe" disabled={!canPrepareAction}
                  onClick={() => onPrepareAction(`领取${letter.sender_name}留给我的信。`, {
                    kind: 'async_letter', letter_id: letter.letter_id, operation: 'pickup',
                  })}>领取来信</button>}
                {incoming && letter.delivery_status === 'delivered' && <small>{letter.read_tick != null ? '已阅读' : '待阅读'}</small>}
                {!incoming && letter.delivery_status === 'pending_delivery' && <small>
                  {letter.pickup_place_name ? `等待对方到${letter.pickup_place_name}取信` : '等待对方到指定地点取信'}
                </small>}
                {!incoming && letter.delivery_status === 'delivered' && <small>已送达</small>}
                {incoming && letter.can_read && <button type="button" className="play-scene-observe" disabled={!canPrepareAction}
                  onClick={() => onPrepareAction(`阅读${letter.sender_name}留给我的信并标记已读。`, {
                    kind: 'async_letter', letter_id: letter.letter_id, operation: 'read',
                  })}>阅读并标记已读<Icon name="arrow-right" size={15} /></button>}
                {!incoming && letter.reply_received && letter.reply_text && <div className="play-scene-letter-reply">
                  <strong>{letter.recipient_name}的回信</strong>
                  <span>{letter.reply_text}</span>
                  {letter.reply_delivered_tick && <small>已送达</small>}
                </div>}
                {incoming && letter.can_reply && <div className="play-scene-letter-reply-form">
                  <label>
                    <span>写一段回信</span>
                    <textarea maxLength={320} value={replyText} disabled={!canPrepareAction}
                      onChange={event => setLetterReplyDrafts(current => ({ ...current, [letter.letter_id]: event.target.value }))}
                      aria-label={`给${letter.sender_name}写回信`} />
                  </label>
                  <button type="button" className="play-scene-observe" disabled={!canPrepareAction || !replyText.trim()}
                    onClick={() => onPrepareAction(`给${letter.sender_name}回信。`, {
                      kind: 'async_letter', letter_id: letter.letter_id, operation: 'reply', reply_text: replyText.trim(),
                    })}>预览回信<Icon name="arrow-right" size={15} /></button>
                </div>}
              </article>
            })}
          </div>
        </section>}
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
        {available && place && macro && <section className="play-scene-section play-scene-macro" aria-label="地区变化">
          <h3><Icon name="spark" size={16} />地区变化</h3>
          {macro.metrics.length > 0 && <dl className="play-scene-macro-metrics">
            {macro.metrics.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}/100</dd></div>)}
          </dl>}
          {macro.activePulses.length > 0 && <div className="play-scene-macro-list">
            <strong>当下脉动</strong>
            <SceneList label="脉动" items={macro.activePulses} render={(pulse, index) => <article key={`${pulse.text}:${index}`} className="play-scene-macro-entry">
              <span>{pulse.text}</span>
              {pulse.mood_hint && <small>{pulse.mood_hint}</small>}
            </article>} />
          </div>}
          {macro.localRumors.length > 0 && <div className="play-scene-macro-list">
            <strong>街头流言</strong>
            <SceneList label="流言" items={macro.localRumors} render={(rumor, index) => {
              const updatedDate = formatDate(rumor.updated_tick)
              return <article key={`${rumor.text}:${index}`} className="play-scene-macro-entry">
                <span>{rumor.text}</span>
                {rumor.carried_from_elsewhere && <small>外地传来</small>}
                {updatedDate && <small>{updatedDate}</small>}
              </article>
            }} />
          </div>}
          {macro.orgStances.length > 0 && <div className="play-scene-macro-list">
            <strong>本地组织动向</strong>
            <SceneList label="动向" items={macro.orgStances} render={(stance, index) => {
              const updatedDate = formatDate(stance.updated_tick)
              return <article key={`${stance.org_name}:${index}`} className="play-scene-macro-entry">
                <strong>{stance.org_name}</strong>
                <span>{stance.summary}</span>
                {stance.clockTitle && <small>相关进程 · {stance.clockTitle}</small>}
                {updatedDate && <small>{updatedDate}</small>}
              </article>
            }} />
          </div>}
          {macro.clocks.length > 0 && <div className="play-scene-macro-list">
            <strong>进行中的进程</strong>
            <SceneList label="进程" items={macro.clocks} render={(clock, index) => <article key={`${clock.title}:${index}`} className="play-scene-macro-entry">
              <strong>{clock.title}</strong>
              <span>{clock.category ? `${macroClockCategoryLabels[clock.category] ?? clock.category} · ` : ''}进度 {clock.progress}/{clock.segments}</span>
            </article>} />
          </div>}
          {macro.worldScars.length > 0 && <div className="play-scene-macro-list">
            <strong>已留下的世界伤痕</strong>
            <SceneList label="伤痕" items={macro.worldScars} render={(scar, index) => {
              const appliedDate = formatDate(scar.applied_tick)
              return <article key={`${scar.title}:${index}`} className="play-scene-macro-entry">
                <strong>{scar.title}</strong><span>{scar.summary}</span>
                {appliedDate && <small>{appliedDate}</small>}
              </article>
            }} />
          </div>}
        </section>}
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

function validSceneFollowups(value: unknown): SceneFollowup[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item): SceneFollowup[] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return []
    const row = item as Record<string, unknown>
    if (typeof row.id !== 'string' || !row.id.trim()
      || typeof row.person_id !== 'string' || !row.person_id.trim()
      || typeof row.person_name !== 'string'
      || typeof row.summary !== 'string' || !row.summary.trim()
      || typeof row.source_label !== 'string'
      || typeof row.tick !== 'string'
      || typeof row.question !== 'string' || !row.question.trim()) return []
    return [{
      id: row.id,
      person_id: row.person_id,
      person_name: row.person_name.trim(),
      summary: row.summary.trim(),
      source_label: row.source_label.trim(),
      tick: row.tick,
      question: row.question.trim(),
    }]
  })
}

function sceneRevisitView(value: unknown): SceneRevisitView | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const revisit = value as Record<string, unknown>
  if (typeof revisit.departed_tick !== 'string' || exactTick(revisit.departed_tick) === null
    || typeof revisit.returned_tick !== 'string' || exactTick(revisit.returned_tick) === null) return null
  const observations = Array.isArray(revisit.observations) ? revisit.observations.flatMap((item): SceneRevisitView['observations'] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return []
    const observation = item as Record<string, unknown>
    if (typeof observation.id !== 'string' || !observation.id.trim()
      || typeof observation.title !== 'string' || !observation.title.trim()) return []
    return [{ id: observation.id, title: observation.title.trim() }]
  }) : []
  return { departed_tick: revisit.departed_tick, returned_tick: revisit.returned_tick, observations }
}

function sceneContinuityView(value: unknown, locationId: string): SceneContinuityView | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const continuity = value as Record<string, unknown>
  if (continuity.location_id !== locationId) return null
  const tick = (candidate: unknown) => {
    if (typeof candidate !== 'string' && typeof candidate !== 'number') return undefined
    const normalized = String(candidate)
    return exactTick(normalized) === null ? undefined : normalized
  }
  const pair = (candidate: unknown, first: string, second: string) => {
    if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return undefined
    const record = candidate as Record<string, unknown>
    const firstTick = tick(record[first])
    const secondTick = tick(record[second])
    return firstTick && secondTick ? [firstTick, secondTick] as const : undefined
  }
  const previousVisit = pair(continuity.previous_visit, 'arrival_tick', 'departure_tick')
  const returnWindow = pair(continuity.return_window, 'departure_tick', 'arrival_tick')
  const sinceReturn = Array.isArray(continuity.since_return) ? continuity.since_return.flatMap((candidate) => {
    if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return []
    const record = candidate as Record<string, unknown>
    if (typeof record.id !== 'string' || !record.id.trim()
      || typeof record.title !== 'string' || !record.title.trim()) return []
    return [{
      id: record.id,
      title: record.title.trim(),
      description: typeof record.description === 'string' && record.description.trim() ? record.description.trim() : undefined,
      observedTick: tick(record.observed_tick),
    }]
  }) : []
  const continuingMatters = Array.isArray(continuity.continuing_matters) ? continuity.continuing_matters.flatMap((candidate): SceneContinuityView['continuingMatters'] => {
    if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return []
    const record = candidate as Record<string, unknown>
    const kind = record.kind
    if (typeof record.id !== 'string' || !record.id.trim()
      || typeof record.title !== 'string' || !record.title.trim()
      || typeof record.summary !== 'string' || !record.summary.trim()
      || (kind !== 'local_observation' && kind !== 'discovered_topic' && kind !== 'public_opportunity')) return []
    const people = Array.isArray(record.people) ? record.people.flatMap((person) => {
      if (!person || typeof person !== 'object' || Array.isArray(person)) return []
      const entry = person as Record<string, unknown>
      const role = entry.role
      if (typeof entry.id !== 'string' || !entry.id.trim() || typeof entry.name !== 'string' || !entry.name.trim()
        || (role !== 'initiator' && role !== 'participant' && role !== 'contact')) return []
      return [{ id: entry.id, name: entry.name.trim(), role: role as 'initiator' | 'participant' | 'contact' }]
    }) : []
    const rawFollowup = record.followup
    let followup: SceneContinuityView['continuingMatters'][number]['followup']
    if (rawFollowup && typeof rawFollowup === 'object' && !Array.isArray(rawFollowup)) {
      const entry = rawFollowup as Record<string, unknown>
      if ((entry.mode === 'ask_gm' || entry.mode === 'roleplay') && typeof entry.text === 'string' && entry.text.trim()) {
        followup = { mode: entry.mode, text: entry.text.trim() }
      }
    }
    return [{
      id: record.id,
      kind,
      title: record.title.trim(),
      summary: record.summary.trim(),
      updated_tick: tick(record.updated_tick),
      evidence_ids: Array.isArray(record.evidence_ids) ? record.evidence_ids.filter((id): id is string => typeof id === 'string') : [],
      people,
      followup,
    }]
  }) : []
  const rawComparison = continuity.scene_comparison
  let comparison: SceneContinuityView['comparison']
  if (rawComparison && typeof rawComparison === 'object' && !Array.isArray(rawComparison)) {
    const record = rawComparison as Record<string, unknown>
    const asOfTick = tick(record.as_of_tick)
    const currentTick = tick(record.current_tick)
    const scope = Array.isArray(record.comparison_scope) ? record.comparison_scope : []
    const readVisible = (candidate: unknown) => Array.isArray(candidate) ? candidate.flatMap((entry) => {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return []
      const visible = entry as Record<string, unknown>
      if (typeof visible.id !== 'string' || !visible.id.trim()
        || typeof visible.name !== 'string' || !visible.name.trim()) return []
      return [{ id: visible.id, name: visible.name.trim() }]
    }) : []
    const previouslyVisiblePeople = readVisible(record.previously_visible_people)
    const currentlyVisiblePeople = readVisible(record.currently_visible_people)
    const previouslyVisibleItems = readVisible(record.previously_visible_items)
    const currentlyVisibleItems = readVisible(record.currently_visible_items)
    if (asOfTick && currentTick && scope.some((entry) => entry === 'visible_people' || entry === 'visible_items')) {
      const currentPersonIds = new Set(currentlyVisiblePeople.map((person) => person.id))
      const previousPersonIds = new Set(previouslyVisiblePeople.map((person) => person.id))
      const currentItemIds = new Set(currentlyVisibleItems.map((item) => item.id))
      const previousItemIds = new Set(previouslyVisibleItems.map((item) => item.id))
      comparison = {
        asOfTick,
        currentTick,
        newlyVisiblePeople: scope.includes('visible_people')
          ? readVisible(record.newly_visible_people).filter((person) => currentPersonIds.has(person.id))
          : [],
        noLongerVisiblePeople: scope.includes('visible_people')
          ? readVisible(record.no_longer_visible_people).filter((person) => previousPersonIds.has(person.id))
          : [],
        newlyVisibleItems: scope.includes('visible_items')
          ? readVisible(record.newly_visible_items).filter((item) => currentItemIds.has(item.id))
          : [],
        noLongerVisibleItems: scope.includes('visible_items')
          ? readVisible(record.no_longer_visible_items).filter((item) => previousItemIds.has(item.id))
          : [],
      }
    }
  }
  return {
    previousVisit: previousVisit ? { arrivalTick: previousVisit[0], departureTick: previousVisit[1] } : undefined,
    returnWindow: returnWindow ? { departureTick: returnWindow[0], arrivalTick: returnWindow[1] } : undefined,
    sinceReturn,
    comparison,
    continuingMatters,
  }
}

function sceneTravelProgress(departedValue: unknown, arrivalValue: unknown, currentTick: bigint | null) {
  const departed = exactTick(departedValue)
  const arrival = exactTick(arrivalValue)
  if (departed === null || arrival === null || currentTick === null || arrival <= departed) return null
  const total = arrival - departed
  const elapsed = currentTick <= departed ? 0n : currentTick >= arrival ? total : currentTick - departed
  return { elapsed, total, remaining: total - elapsed, percent: Number(elapsed * 10_000n / total) / 100 }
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

function exactTick(value: unknown): bigint | null {
  if (typeof value === 'number') return Number.isSafeInteger(value) ? BigInt(value) : null
  return typeof value === 'string' && /^-?\d+$/.test(value) ? BigInt(value) : null
}

function ScenePerson({ person, relation, state, formatDate, canTalk, onPrepareDraft }: {
  person: CharacterEntity
  relation?: RelationView
  state?: WorldState
  formatDate: (value: unknown) => string | undefined
  canTalk: boolean
  onPrepareDraft: (draft: SceneDraft) => void
}) {
  const name = person.name?.trim()
  const role = publicText(person.components?.public_role)
  const mood = innerMood(person)
  const reputation = innerReputation(person)
  const dimensions = Object.entries(relation?.dimensions ?? {})
  const relationType = publicText(relation?.label_display) || relationTypeLabels[relation?.label ?? '']
  const schedule = state?.scene_npc_readback?.[person.id]?.public_schedule ?? []
  const knownChanges = state?.scene_npc_readback?.[person.id]?.known_changes ?? []
  const lastContact = formatDate(state?.scene_npc_readback?.[person.id]?.last_contact_tick)
  const scheduleDifference = state?.scene_npc_readback?.[person.id]?.schedule_difference
  const promises = (state?.own_promises ?? []).filter((promise) => promise.counterparty_id === person.id
    && promise.status === 'active' && Boolean(promise.text))
  const meetings = (state?.own_relationship_invitations ?? []).filter((invitation) => invitation.meeting
    && (invitation.status === 'pending' || invitation.status === 'accepted')
    && (invitation.proposer_id === person.id || invitation.invitee_id === person.id))
  const daySeconds = state?.calendar?.day_seconds ?? 0
  const yearDays = state?.calendar?.year_days ?? 0
  return <article className="play-scene-person">
    <div className="play-scene-person-row">
      <span className="play-scene-initial" aria-hidden="true">{initials(name ?? '未')}</span>
      <span><strong>{name || '未命名人物'}</strong>{role && <small>{role}</small>}{relationType && <small className="play-scene-person-relation">关系 · {relationType}</small>}{mood && <small className="play-scene-person-mood">心境 · {mood}</small>}{reputation.length > 0 && <small className="play-scene-person-mood">口碑 · {reputation.join(' / ')}</small>}</span>
      {name && person.status === 'active' && <div className="play-scene-person-actions">
        <button type="button" className="play-scene-talk" aria-label={`与${name}交谈`} disabled={!canTalk}
          onClick={() => onPrepareDraft({ mode: 'roleplay', text: `我向「${name}」开口：“你好。”`, source: { kind: 'person', id: person.id } })}>
          <Icon name="message" size={15} />交谈
        </button>
        <button type="button" className="play-scene-talk play-scene-life-question" aria-label={`向${name}问问近况`}
          disabled={!canTalk} onClick={() => onPrepareDraft(scenePersonLifeQuestionDraft({ id: person.id, name }))}>
          <Icon name="edit" size={15} />问问近况
        </button>
      </div>}
    </div>
    {(schedule.length > 0 || knownChanges.length > 0 || promises.length > 0 || meetings.length > 0 || lastContact) && <details className="play-scene-relation play-scene-person-readback">
      <summary>作息、约定与近况</summary>
      {lastContact && <p>上次交谈 · {lastContact}</p>}
      {scheduleDifference && <p>这个时段通常在{scheduleDifference.usual_place_name}，此刻在{scheduleDifference.current_place_name ?? '这里'}。可当面询问安排有何变化。</p>}
      {schedule.length > 0 && <>
        <strong>通常的公开作息</strong>
        <ul>{schedule.map((window, index) => <li key={index}>
          {window.place_name} · {routineLabels[window.activity] ?? window.activity} ·
          {' '}{window.every_days > 1 ? `每 ${window.every_days} 日` : '每日'} {formatSceneClock(window.start_second)} 起，
          持续 {formatWorldDuration(BigInt(window.duration_seconds), daySeconds, yearDays)}
        </li>)}</ul>
      </>}
      {(promises.length > 0 || meetings.length > 0) && <>
        <strong>与我的约定</strong>
        <ul>
          {promises.map((promise) => <li key={promise.promise_id}>{promise.text}{promise.deadline_tick != null && <small>{formatDate(promise.deadline_tick)}</small>}</li>)}
          {meetings.map((invitation) => <li key={invitation.invitation_id}>
            {invitation.status === 'accepted' ? '已接受的会面' : '待回应的邀约'}{invitation.meeting_venue_name && ` · ${invitation.meeting_venue_name}`}
            <small>{formatDate(invitation.meeting?.start_tick)}</small>
          </li>)}
        </ul>
      </>}
      {knownChanges.length > 0 && <>
        <strong>我获知的近况</strong>
        <ul>{knownChanges.map((record, index) => <li key={index}><q>{record.claim}</q><small>{formatDate(record.received_tick)}</small></li>)}</ul>
      </>}
    </details>}
    {dimensions.length > 0 && <details className="play-scene-relation">
      <summary>我对{name || '这位人物'}的关系记录</summary>
      <dl>{dimensions.map(([dimension, value]) => <div key={dimension}><dt>{relationLabels[dimension] ?? dimension}</dt><dd>{value}</dd></div>)}</dl>
    </details>}
  </article>
}

type PlayerStatusView = {
  summary: string
  health?: { current?: number; maximum?: number; injuries: { title: string; severity?: number; description?: string }[]; conditions: string[] }
  needs: { id: string; label: string; value: number; critical: boolean }[]
  resources: { id: string; label: string; balance: string }[]
  moreResources: number
}

function playerStatusView(player?: CharacterEntity, state?: WorldState): PlayerStatusView | null {
  if (!player) return null
  const healthValue = objectValue(player.components?.health)
  const current = safeInteger(healthValue.current)
  const maximum = safeInteger(healthValue.maximum)
  const injuries = Array.isArray(healthValue.injuries) ? healthValue.injuries.flatMap((value) => {
    const injury = objectValue(value)
    if (injury.treated === true) return []
    const title = publicText(injury.injury_type) || publicText(injury.description)
    if (!title) return []
    const severity = safeInteger(injury.severity)
    return [{ title, severity: severity ?? undefined, description: publicText(injury.description) }]
  }) : []
  const conditions = Array.isArray(healthValue.conditions)
    ? healthValue.conditions.flatMap((value) => typeof value === 'string' && value.trim() ? [value.trim()] : [])
    : []
  const health = current !== null && maximum !== null && maximum > 0
    && (current < maximum || injuries.length > 0 || conditions.length > 0)
    ? { current, maximum, injuries, conditions }
    : injuries.length || conditions.length
      ? { current: current ?? undefined, maximum: maximum ?? undefined, injuries, conditions }
      : undefined

  const needsValue = objectValue(player.components?.needs)
  const needs = Object.entries(needsValue).flatMap(([id, value]) => {
    if (id === 'custom') return Object.entries(objectValue(value)).flatMap(([customId, customValue]) => needStatus(customId, customValue))
    return needStatus(id, value)
  }).sort((left, right) => left.value - right.value)

  const resources = Object.entries(state?.resources ?? {}).flatMap(([id, account]) => {
    if (account.owner_id !== player.id || !isPositiveAmount(account.balance)) return []
    return [{ id, label: account.resource_id, balance: account.balance }]
  }).slice(0, 4)
  const totalResources = Object.values(state?.resources ?? {}).filter((account) => account.owner_id === player.id && isPositiveAmount(account.balance)).length
  const summary = [
    health ? health.current !== undefined && health.maximum !== undefined ? `健康 ${health.current}/${health.maximum}` : '存在健康状况' : '',
    needs.length ? `${needs.length} 项需求偏低` : '',
    totalResources ? `${totalResources} 项可用资源` : '',
  ].filter(Boolean).join(' · ')
  if (!summary) return null
  return { summary, health, needs, resources, moreResources: Math.max(0, totalResources - resources.length) }
}

function needStatus(id: string, value: unknown): PlayerStatusView['needs'] {
  const need = objectValue(value)
  const current = safeInteger(need.value)
  if (current === null) return []
  const desired = safeInteger(need.desired) ?? 80
  const criticalBelow = safeInteger(need.critical_below) ?? 20
  if (current >= desired || current > Math.max(criticalBelow, desired - 20)) return []
  return [{ id, label: needLabels[id] ?? id, value: current, critical: current <= criticalBelow }]
}

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function safeInteger(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) ? value : null
}

function isPositiveAmount(value: string): boolean {
  const amount = Number(value)
  return Number.isFinite(amount) && amount > 0
}

function innerMood(person?: CharacterEntity) {
  const innerState = person?.components?.inner_state
  if (!innerState || typeof innerState !== 'object' || Array.isArray(innerState)) return ''
  return publicText((innerState as Record<string, unknown>).mood)
}

function innerReputation(person?: CharacterEntity): string[] {
  const innerState = person?.components?.inner_state
  if (!innerState || typeof innerState !== 'object' || Array.isArray(innerState)) return []
  const raw = (innerState as Record<string, unknown>).public_reputation
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is string => typeof item === 'string' && item.trim().length > 0).map(item => item.trim()).slice(0, 3)
}

function innerUnreadNotes(person?: CharacterEntity): UnreadNoteView[] {
  const innerState = person?.components?.inner_state
  if (!innerState || typeof innerState !== 'object' || Array.isArray(innerState)) return []
  const raw = (innerState as Record<string, unknown>).unread_notes
  if (!Array.isArray(raw)) return []
  return raw.flatMap((item): UnreadNoteView[] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return []
    const note = item as Record<string, unknown>
    if (typeof note.note_id !== 'string' || typeof note.sender_name !== 'string' || typeof note.text !== 'string') return []
    if (!note.text.trim()) return []
    const sentTick = typeof note.sent_tick === 'string' || typeof note.sent_tick === 'number' ? note.sent_tick : undefined
    return [{ note_id: note.note_id, sender_name: note.sender_name.trim() || '有人', text: note.text.trim(), sent_tick: sentTick }]
  }).slice(0, 5)
}

function sceneAtmosphereLead(placeName: string, macro: MacroStateView): string {
  const fragments: string[] = []
  const pulse = macro.activePulses.at(-1)
  const stance = macro.orgStances.at(-1)
  const rumor = macro.localRumors.at(-1)
  if (pulse) fragments.push(pulse.text)
  if (stance) fragments.push(stance.summary.startsWith(stance.org_name) ? stance.summary : stance.org_name + ' · ' + stance.summary)
  else if (rumor) fragments.push('当地传闻：' + rumor.text)
  if (!fragments.length) return ''
  const sentences = fragments.map(fragment => /[。！？.!?…”」』]$/.test(fragment) ? fragment : fragment + '。')
  return `${placeName}眼下：${sentences.join(' ')}`
}

function macroStateView(value: unknown): MacroStateView | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const macro = value as Record<string, unknown>
  const metrics = Object.entries(macroMetricLabels).flatMap(([key, label]) => {
    const metric = macro[key]
    return typeof metric === 'number' && Number.isSafeInteger(metric) && metric >= 0 && metric <= 100 ? [{ label, value: metric }] : []
  })
  const clocks = Array.isArray(macro.clocks) ? macro.clocks.flatMap((value): MacroClockView[] => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return []
    const clock = value as Record<string, unknown>
    if (typeof clock.title !== 'string' || !clock.title.trim() || typeof clock.progress !== 'number' || typeof clock.segments !== 'number'
      || !Number.isSafeInteger(clock.progress) || !Number.isSafeInteger(clock.segments) || clock.progress < 0
      || clock.segments <= 0 || clock.progress > clock.segments) return []
    return [{ id: typeof clock.clock_id === 'string' ? clock.clock_id : undefined, title: clock.title, category: typeof clock.category === 'string' ? clock.category : undefined,
      progress: clock.progress, segments: clock.segments }]
  }) : []
  const worldScars = Array.isArray(macro.world_scars) ? macro.world_scars.flatMap((value): WorldScarView[] => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return []
    const scar = value as Record<string, unknown>
    if (typeof scar.title !== 'string' || !scar.title.trim() || typeof scar.summary !== 'string' || !scar.summary.trim()) return []
    const appliedTick = typeof scar.applied_tick === 'string' || typeof scar.applied_tick === 'number' ? scar.applied_tick : undefined
    return [{ title: scar.title, summary: scar.summary, applied_tick: appliedTick }]
  }).sort((left, right) => {
    const leftTick = exactTick(left.applied_tick)
    const rightTick = exactTick(right.applied_tick)
    return leftTick === null || rightTick === null ? 0 : leftTick > rightTick ? -1 : leftTick < rightTick ? 1 : 0
  }) : []
  const activePulses = Array.isArray(macro.active_pulses) ? macro.active_pulses.flatMap((item): WorldPulseView[] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return []
    const pulse = item as Record<string, unknown>
    if (typeof pulse.text !== 'string' || !pulse.text.trim()) return []
    const moodHint = typeof pulse.mood_hint === 'string' && pulse.mood_hint.trim() ? pulse.mood_hint.trim() : undefined
    return [{ text: pulse.text.trim(), mood_hint: moodHint }]
  }) : []
  const localRumors = Array.isArray(macro.local_rumors) ? macro.local_rumors.flatMap((item): LocalRumorView[] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return []
    const rumor = item as Record<string, unknown>
    if (typeof rumor.text !== 'string' || !rumor.text.trim()) return []
    const updatedTick = typeof rumor.updated_tick === 'string' || typeof rumor.updated_tick === 'number' ? rumor.updated_tick : undefined
    return [{ text: rumor.text.trim(), updated_tick: updatedTick, carried_from_elsewhere: rumor.carried_from_elsewhere === true }]
  }) : []
  const orgStances = Array.isArray(macro.org_stances) ? macro.org_stances.flatMap((item): OrgStanceView[] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return []
    const stance = item as Record<string, unknown>
    if (typeof stance.org_name !== 'string' || !stance.org_name.trim() || typeof stance.summary !== 'string' || !stance.summary.trim()) return []
    const updatedTick = typeof stance.updated_tick === 'string' || typeof stance.updated_tick === 'number' ? stance.updated_tick : undefined
    const linkedClock = typeof stance.related_clock_id === 'string' ? clocks.find(clock => clock.id === stance.related_clock_id) : undefined
    return [{ org_name: stance.org_name.trim(), summary: stance.summary.trim(), updated_tick: updatedTick, clockTitle: linkedClock?.title }]
  }) : []
  return metrics.length || clocks.length || worldScars.length || activePulses.length || localRumors.length || orgStances.length
    ? { metrics, clocks, worldScars, activePulses, localRumors, orgStances }
    : undefined
}

function formatSceneClock(seconds: number) {
  const hours = Math.floor(seconds / 3_600)
  const minutes = Math.floor(seconds / 60) % 60
  const remainingSeconds = seconds % 60
  return (remainingSeconds ? [hours, minutes, remainingSeconds] : [hours, minutes])
    .map((part) => String(part).padStart(2, '0')).join(':')
}

function SceneStage({ stage, people }: { stage?: PlaySceneStage; people: Map<string, CharacterEntity> }) {
  const background = mediaSource(stage?.background)
  const portraits = positions.flatMap((position) => {
    const portrait = stage?.portraits?.find((entry) => entry.position === position && people.has(entry.entityId))
    if (!portrait) return []
    const person = people.get(portrait.entityId)
    if (!person) return []
    return [{ portrait, name: person.name?.trim() || '未命名人物' }]
  })

  return <>
    <div className="play-scene-landscape" aria-hidden="true">
      <div className="play-scene-ridge" />
      {background && <img src={background} alt="" className="play-scene-backdrop" />}
    </div>
    {portraits.length > 0 && <div className="play-scene-stage" aria-label="场景立绘">
      {portraits.map(({ portrait, name }) => {
        const source = mediaSource(portrait.asset)
        const speaking = portrait.entityId === stage?.activeSpeakerId
        const emotion = portrait.emotion ? emotionLabels[portrait.emotion] : undefined
        return <figure key={portrait.position} data-position={portrait.position} data-speaking={speaking}>
          {source ? <img src={source} alt="" /> : <span className="play-scene-stage-initial" aria-hidden="true">{initials(name)}</span>}
          <figcaption><strong>{name}</strong>{(speaking || emotion) && <small>{[speaking ? '正在说话' : '', emotion].filter(Boolean).join(' · ')}</small>}</figcaption>
        </figure>
      })}
    </div>}
  </>
}

function mediaSource(basename?: string) {
  return basename && /^[\w.-]+\.(?:avif|jpe?g|png|webp)$/.test(basename) ? sceneMedia[`../assets/scenes/${basename}`] : undefined
}

function publicText(value: unknown) {
  return typeof value === 'string' ? value.trim() : ''
}
