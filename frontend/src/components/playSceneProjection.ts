import type { CharacterEntity, WorldState } from '../api/client'
import { exactTick, publicText } from './playSceneValues'
const macroMetricLabels = {
  prosperity: '繁荣', order: '治安', tension: '张力', cultural_shift: '思潮变化',
} as const

const needLabels: Record<string, string> = {
  food: '食物', water: '饮水', rest: '休息', shelter: '住所', safety: '安全', health: '健康', social: '社交', belonging: '归属',
}

type MacroClockView = { id?: string; title: string; category?: string; progress: number; segments: number }
type WorldScarView = { title: string; summary: string; applied_tick?: string | number }
type WorldPulseView = { text: string; mood_hint?: string }
type LocalRumorView = { text: string; updated_tick?: string | number; carried_from_elsewhere?: boolean }
type OrgStanceView = { clockTitle?: string; org_name: string; summary: string; updated_tick?: string | number }
type UnreadNoteView = { note_id: string; sender_name: string; text: string; sent_tick?: string | number }
export type MacroStateView = {
  metrics: { label: string; value: number }[]
  clocks: MacroClockView[]
  worldScars: WorldScarView[]
  activePulses: WorldPulseView[]
  localRumors: LocalRumorView[]
  orgStances: OrgStanceView[]
}


export type PlayerStatusView = {
  summary: string
  health?: { current?: number; maximum?: number; injuries: { title: string; severity?: number; description?: string }[]; conditions: string[] }
  needs: { id: string; label: string; value: number; critical: boolean }[]
  resources: { id: string; label: string; balance: string }[]
  moreResources: number
}

export function playerStatusView(player?: CharacterEntity, state?: WorldState): PlayerStatusView | null {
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


export function innerMood(person?: CharacterEntity) {
  const innerState = person?.components?.inner_state
  if (!innerState || typeof innerState !== 'object' || Array.isArray(innerState)) return ''
  return publicText((innerState as Record<string, unknown>).mood)
}

export function innerReputation(person?: CharacterEntity): string[] {
  const innerState = person?.components?.inner_state
  if (!innerState || typeof innerState !== 'object' || Array.isArray(innerState)) return []
  const raw = (innerState as Record<string, unknown>).public_reputation
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is string => typeof item === 'string' && item.trim().length > 0).map(item => item.trim()).slice(0, 3)
}

export function innerUnreadNotes(person?: CharacterEntity): UnreadNoteView[] {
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


export function sceneAtmosphereLead(placeName: string, macro: MacroStateView): string {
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

export function macroStateView(value: unknown): MacroStateView | undefined {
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
