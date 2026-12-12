import type { SceneContinuity, SceneFollowup } from '../api/client'
import { exactTick } from './playSceneValues'

export type SceneRevisitView = { departed_tick: string; returned_tick: string; observations: { id: string; title: string }[] }
export type SceneContinuityView = {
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
    changes: { id: string; name: string; description: string }[]
  }
  continuingMatters: NonNullable<SceneContinuity['continuing_matters']>
}
export function validSceneFollowups(value: unknown): SceneFollowup[] {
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

export function sceneRevisitView(value: unknown): SceneRevisitView | null {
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

export function sceneContinuityView(value: unknown, locationId: string): SceneContinuityView | null {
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
      || (kind !== 'local_observation' && kind !== 'discovered_topic' && kind !== 'public_opportunity' && kind !== 'public_change')) return []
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
    const changes = Array.isArray(record.changes) ? record.changes.flatMap((candidate) => {
      if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return []
      const change = candidate as Record<string, unknown>
      if (typeof change.id !== 'string' || !change.id.trim()
        || typeof change.name !== 'string' || !change.name.trim()
        || typeof change.description !== 'string' || !change.description.trim()) return []
      return [{ id: change.id, name: change.name.trim(), description: change.description.trim() }]
    }) : []
    if (asOfTick && currentTick && scope.some((entry) => entry === 'visible_people' || entry === 'visible_items' || entry === 'public_changes')) {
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
        changes,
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

export function sceneTravelProgress(departedValue: unknown, arrivalValue: unknown, currentTick: bigint | null) {
  const departed = exactTick(departedValue)
  const arrival = exactTick(arrivalValue)
  if (departed === null || arrival === null || currentTick === null || arrival <= departed) return null
  const total = arrival - departed
  const elapsed = currentTick <= departed ? 0n : currentTick >= arrival ? total : currentTick - departed
  return { elapsed, total, remaining: total - elapsed, percent: Number(elapsed * 10_000n / total) / 100 }
}
