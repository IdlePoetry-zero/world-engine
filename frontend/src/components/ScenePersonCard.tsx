import type { CharacterEntity, RelationView, WorldState } from '../api/client'
import { scenePersonLifeQuestionDraft, type SceneDraft } from '../sceneDraft'
import { initials } from '../utils'
import { formatWorldDuration } from '../worldTime'
import { Icon } from './Icon'
import { localizeKnownOccupationLabel, localizeKnownRelationshipLabel } from '../localization'
import { innerMood, innerReputation } from './playSceneProjection'
import { publicText } from './playSceneValues'

const relationLabels: Record<string, string> = {
  familiarity: '熟悉度', trust: '信任', affinity: '亲近', respect: '尊重', fear: '畏惧', resentment: '怨恨', gratitude: '感激',
}
const relationTypeLabels: Record<string, string> = {
  stranger: '陌生人', acquaintance: '熟人', colleague: '同事', neighbor: '邻里', friend: '好友',
  close_friend: '挚友', romantic_interest: '暧昧对象', partner: '爱人', family: '视为家人',
  rival: '竞争对手', disliked: '看不顺眼', enemy: '仇敌',
}
const routineLabels: Record<string, string> = { rest: '休息', work: '工作', study: '学习', socialize: '社交' }

export function ScenePersonCard({ person, relation, state, formatDate, canTalk, onPrepareDraft }: {
  person: CharacterEntity
  relation?: RelationView
  state?: WorldState
  formatDate: (value: unknown) => string | undefined
  canTalk: boolean
  onPrepareDraft: (draft: SceneDraft) => void
}) {
  const name = person.name?.trim()
  const role = localizeKnownOccupationLabel(publicText(person.components?.public_role))
  const mood = innerMood(person)
  const reputation = innerReputation(person)
  const dimensions = Object.entries(relation?.dimensions ?? {})
  const relationDisplay = localizeKnownRelationshipLabel(publicText(relation?.label_display))
  const relationType = relationDisplay || relationTypeLabels[relation?.label ?? '']
  const readback = state?.scene_npc_readback?.[person.id]
  const schedule = readback?.public_schedule ?? []
  const knownChanges = readback?.known_changes ?? []
  const lastContact = formatDate(readback?.last_contact_tick)
  const scheduleDifference = readback?.schedule_difference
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
          {' '}{window.every_days > 1 ? `每 ${window.every_days} 日` : '每日'} {formatClock(window.start_second)} 起，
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

function formatClock(seconds: number) {
  const hours = Math.floor(seconds / 3_600)
  const minutes = Math.floor(seconds / 60) % 60
  const remainingSeconds = seconds % 60
  return (remainingSeconds ? [hours, minutes, remainingSeconds] : [hours, minutes])
    .map((part) => String(part).padStart(2, '0')).join(':')
}
