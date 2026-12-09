import { useState } from 'react'
import type { CharacterEntity, JobStatusRecord, LifeArrangement, LifeArrangementInterruptKind, LifeArrangementUpdateRequest } from '../api/client'
import { api } from '../api/client'
import { errorMessage } from '../utils'
import { formatWorldDuration, formatWorldRelativeTick } from '../worldTime'
import { Icon } from './Icon'
import './LifeArrangementPanel.css'

type ContactOption = Pick<CharacterEntity, 'id' | 'name'>
type InterruptDraft = { kind: LifeArrangementInterruptKind; contact_id?: string }

const interruptLabels: Record<string, string> = {
  contact_arrives: '联系人来访',
  message_received: '收到联系人的新消息或信件',
  combat_started: '进入战斗',
}
const jobStatusLabels: Record<string, string> = {
  paused: '已暂停', succeeded: '已完成', failed: '已失败', cancelled: '已取消',
}

function interruptKey(value: InterruptDraft): string {
  return `${value.kind}:${value.contact_id ?? ''}`
}

function initialInterrupts(arrangement: LifeArrangement): InterruptDraft[] {
  return arrangement.interrupt_conditions.flatMap((condition) => {
    if (condition.kind !== 'contact_arrives' && condition.kind !== 'message_received' && condition.kind !== 'combat_started') return []
    return [{ kind: condition.kind, ...(typeof condition.contact_id === 'string' ? { contact_id: condition.contact_id } : {}) }]
  })
}

function cleanTopics(value: string): string[] {
  return value.split(/\r?\n/).map((topic) => topic.trim()).filter(Boolean)
}

function exactTick(value: unknown): bigint | null {
  if (typeof value !== 'string' || !/^-?\d+$/.test(value)) return null
  try { return BigInt(value) } catch { return null }
}

function reportOutcomeLabel(outcome: string): string {
  if (outcome === 'matched') return '有可核对的暂停回执'
  if (outcome === 'receipt_history_incomplete') return '回执记录不完整，无法判断'
  return '没有相应的可核对回执'
}

export function LifeArrangementPanel({ job, stateVersion, daySeconds = 86_400, yearDays = 360, contacts, onUpdated, onRefresh }: {
  job: JobStatusRecord
  stateVersion: string
  daySeconds?: number
  yearDays?: number
  contacts: readonly ContactOption[]
  onUpdated: (job: JobStatusRecord) => void
  onRefresh: () => void
}) {
  const arrangement = job.life_arrangement
  const [editing, setEditing] = useState(false)
  const [goalText, setGoalText] = useState('')
  const [routineText, setRoutineText] = useState('')
  const [topicsText, setTopicsText] = useState('')
  const [interrupts, setInterrupts] = useState<InterruptDraft[]>([])
  const [editingRevision, setEditingRevision] = useState<number | null>(null)
  const [interruptsTouched, setInterruptsTouched] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  if (!arrangement) return null

  const knownInterrupts = initialInterrupts(arrangement)
  const availableContactIds = new Set(contacts.map((contact) => contact.id))
  const staleContacts = interrupts.filter((condition) => condition.kind !== 'combat_started'
    && (!condition.contact_id || !availableContactIds.has(condition.contact_id)))
  const topics = cleanTopics(topicsText)
  const expectedVersion = /^\d+$/.test(stateVersion) ? stateVersion : null
  const hasTextChanges = goalText.trim() !== (arrangement.goal_text ?? '')
    || routineText.trim() !== (arrangement.routine_text ?? '')
    || JSON.stringify(topics) !== JSON.stringify(arrangement.report_topics)
  const hasInterruptChanges = interruptsTouched && JSON.stringify(
    [...interrupts].map(interruptKey).sort(),
  ) !== JSON.stringify([...knownInterrupts].map(interruptKey).sort())
  const hasChanges = hasTextChanges || hasInterruptChanges

  const setInterrupt = (condition: InterruptDraft, checked: boolean) => {
    const key = interruptKey(condition)
    setInterrupts((current) => checked
      ? current.some((item) => interruptKey(item) === key) ? current : [...current, condition]
      : current.filter((item) => interruptKey(item) !== key))
    setInterruptsTouched(true)
    setError(null)
  }

  const cancelEdit = () => {
    setGoalText(arrangement.goal_text ?? '')
    setRoutineText(arrangement.routine_text ?? '')
    setTopicsText(arrangement.report_topics.join('\n'))
    setInterrupts(knownInterrupts)
    setInterruptsTouched(false)
    setEditingRevision(null)
    setEditing(false)
    setError(null)
  }

  const beginEdit = () => {
    setGoalText(arrangement.goal_text ?? '')
    setRoutineText(arrangement.routine_text ?? '')
    setTopicsText(arrangement.report_topics.join('\n'))
    setInterrupts(knownInterrupts)
    setInterruptsTouched(false)
    setEditingRevision(arrangement.revision)
    setEditing(true)
    setMessage(null)
    setError(null)
  }

  const save = async () => {
    if (!expectedVersion || !hasChanges || busy) return
    if (topics.length > 12 || topics.some((topic) => topic.length > 160)) {
      setError('最多可保存 12 个主题，每项不超过 160 个字符。')
      return
    }
    if (interruptsTouched && staleContacts.length) {
      setError('已更改暂停条件。请先移除当前角色视角中不可见的联系人条件，再保存。')
      return
    }
    const request: LifeArrangementUpdateRequest = {
      expected_revision: editingRevision ?? arrangement.revision,
      expected_state_version: expectedVersion,
    }
    if (goalText.trim() !== (arrangement.goal_text ?? '')) request.goal_text = goalText.trim() || null
    if (routineText.trim() !== (arrangement.routine_text ?? '')) request.routine_text = routineText.trim() || null
    if (JSON.stringify(topics) !== JSON.stringify(arrangement.report_topics)) request.report_topics = topics
    if (hasInterruptChanges) request.interrupt_when = interrupts
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      onUpdated(await api.updateJobArrangement(job.job_id, request))
      setEditing(false)
      setEditingRevision(null)
      setMessage('安排已保存；任务仍保持暂停。')
      onRefresh()
    } catch (reason) {
      setError(errorMessage(reason))
      onRefresh()
    } finally {
      setBusy(false)
    }
  }

  const report = job.life_arrangement_report
  const reportFromTick = report ? exactTick(report.from_tick) : null
  const reportThroughTick = report ? exactTick(report.through_tick) : null
  const reportCommittedTicks = report ? exactTick(report.committed_ticks) : null

  return <section className="life-arrangement" aria-label="我的长期安排">
    <div className="life-arrangement-heading">
      <h3><Icon name="timeline" size={15} />我的长期安排</h3>
      <span>{jobStatusLabels[job.status] ?? job.status}</span>
    </div>
    {arrangement.intent_text && <details className="life-arrangement-source">
      <summary>查看授权时的原始说明</summary>
      <p>{arrangement.intent_text}</p>
    </details>}
    {!editing ? <div className="life-arrangement-readback">
      {arrangement.goal_text && <p><strong>目标</strong>{arrangement.goal_text}</p>}
      {arrangement.routine_text && <p><strong>日常安排</strong>{arrangement.routine_text}</p>}
      {arrangement.report_topics.length > 0 && <div>
        <strong>关注主题</strong>
        <ul>{arrangement.report_topics.map((topic, index) => <li key={`${index}:${topic}`}>{topic}</li>)}</ul>
      </div>}
      {arrangement.interrupt_conditions.length > 0 && <div>
        <strong>暂停条件</strong>
        <ul>{arrangement.interrupt_conditions.map((condition, index) => <li key={`${index}:${condition.kind}:${condition.contact_id ?? ''}`}>
          {condition.kind === 'combat_started' ? interruptLabels[condition.kind]
            : `${condition.contact_name || '联系人'} · ${interruptLabels[condition.kind] ?? '暂停条件'}`}
        </li>)}</ul>
      </div>}
      {!arrangement.goal_text && !arrangement.routine_text && arrangement.report_topics.length === 0 && arrangement.interrupt_conditions.length === 0 && <p>已保存这项行动的授权说明。</p>}
      {job.status === 'paused' && <button type="button" className="life-arrangement-button" onClick={beginEdit}>
        <Icon name="edit" size={14} />编辑暂停安排
      </button>}
      {job.status === 'paused' && <small className="life-arrangement-resume-note">保存后任务仍保持暂停；需要时可使用本任务的“恢复”操作继续。</small>}
    </div> : <div className="life-arrangement-editor">
      <label><span>持续目标</span><textarea maxLength={1000} value={goalText} onChange={(event) => setGoalText(event.target.value)} /></label>
      <label><span>日常安排说明</span><textarea maxLength={1000} value={routineText} onChange={(event) => setRoutineText(event.target.value)} /></label>
      <label><span>汇报关注主题 <small>每行一项；最多 12 项，每项 160 字。</small></span>
        <textarea maxLength={1931} value={topicsText} onChange={(event) => setTopicsText(event.target.value)} />
      </label>
      <fieldset className="life-arrangement-interrupts">
        <legend>遇到这些情况时暂停</legend>
        <small>联系人只从当前角色视角可见的人物中选择。</small>
        <label><input type="checkbox" checked={interrupts.some((item) => item.kind === 'combat_started')}
          onChange={(event) => setInterrupt({ kind: 'combat_started' }, event.target.checked)} />进入战斗</label>
        {contacts.map((contact) => <div className="life-arrangement-contact" key={contact.id}>
          <strong>{contact.name || '未命名联系人'}</strong>
          {(['contact_arrives', 'message_received'] as const).map((kind) => {
            const condition = { kind, contact_id: contact.id }
            return <label key={kind}><input type="checkbox" checked={interrupts.some((item) => interruptKey(item) === interruptKey(condition))}
              onChange={(event) => setInterrupt(condition, event.target.checked)} />{interruptLabels[kind]}</label>
          })}
        </div>)}
        {staleContacts.length > 0 && <div className="life-arrangement-stale">
          <p>以下联系人目前不在角色可见的人物中。只改文字时会保留这些暂停条件；若要编辑暂停条件，请先移除它们。</p>
          {staleContacts.map((condition, index) => {
            const source = arrangement.interrupt_conditions.find((item) => item.kind === condition.kind && item.contact_id === condition.contact_id)
            return <label key={`${index}:${interruptKey(condition)}`}><input type="checkbox" checked={interrupts.some((item) => interruptKey(item) === interruptKey(condition))}
              onChange={(event) => setInterrupt(condition, event.target.checked)} />{source?.contact_name || '联系人'} · {interruptLabels[condition.kind]}</label>
          })}
        </div>}
      </fieldset>
      {error && <p className="life-arrangement-error" role="alert">{error}</p>}
      <div className="life-arrangement-form-actions">
        <button type="button" className="life-arrangement-button primary" disabled={!hasChanges || busy || !expectedVersion} onClick={() => void save()}>
          {busy ? '正在保存…' : '保存暂停安排'}
        </button>
        <button type="button" className="life-arrangement-button" disabled={busy} onClick={cancelEdit}>取消</button>
      </div>
    </div>}
    {message && <p className="life-arrangement-message" role="status">{message}</p>}
    {report && <section className="life-arrangement-report" aria-label="本次行动回执">
      <h4>本次行动回执</h4>
      <p>{jobStatusLabels[report.status] ?? report.status} · {reportFromTick !== null ? formatWorldRelativeTick(reportFromTick, daySeconds, yearDays) : '起点未知'} – {reportThroughTick !== null ? formatWorldRelativeTick(reportThroughTick, daySeconds, yearDays) : '时间未知'}
        {reportCommittedTicks !== null && <> · 已结算 {formatWorldDuration(reportCommittedTicks, daySeconds, yearDays)}</>}</p>
      {(report.entries ?? []).map((entry, index) => <article key={`${index}:${entry.topic}`}>
        <strong>{entry.topic}</strong>
        <span>{reportOutcomeLabel(entry.outcome)}</span>
        {entry.summary && <small>{entry.summary}</small>}
        {entry.matches?.map((match, matchIndex) => {
          const tick = exactTick(match.tick)
          return <small key={`${matchIndex}:${match.kind}:${match.tick}`}>
            {match.contact_name ? `${match.contact_name} · ` : ''}{match.summary}{tick !== null && <> · {formatWorldRelativeTick(tick, daySeconds, yearDays)}</>}
          </small>
        })}
      </article>)}
    </section>}
  </section>
}
