import type { SceneContinuity, SceneFollowup } from './api/client'

export type SceneDraftSource = { kind: 'opportunity' | 'investigation' | 'person' | 'followup' | 'observation' | 'continuity'; id: string }
export type SceneDialogueContext = { kind: 'followup' | 'continuity'; id: string }
export type SceneDraft = {
  mode: 'ask_gm' | 'roleplay' | 'action'
  text: string
  source?: SceneDraftSource
  dialogueTargetId?: string
  dialogueContext?: SceneDialogueContext
  dialogueTargetCleared?: true
}
export type ComposerMode = 'auto' | 'ask_gm' | 'roleplay' | 'action' | 'author'
export type BoundSceneDraft = SceneDraft & { source: SceneDraftSource; sceneKey: string }
export type PlayDraftState = { text: string; mode: ComposerMode; sceneDraft: BoundSceneDraft | null }

export function emptyPlayDraftState(): PlayDraftState {
  return { text: '', mode: 'auto', sceneDraft: null }
}

export function sceneFollowupDraft(followup: SceneFollowup): SceneDraft {
  return {
    mode: 'roleplay', text: followup.question, source: { kind: 'followup', id: followup.id },
    dialogueTargetId: followup.person_id, dialogueContext: { kind: 'followup', id: followup.id },
  }
}

export function clearSceneDraftDialogueTarget(draft: BoundSceneDraft): BoundSceneDraft {
  const unbound = { ...draft }
  delete unbound.dialogueTargetId
  delete unbound.dialogueContext
  return { ...unbound, dialogueTargetCleared: true }
}

export function scenePersonLifeQuestionDraft(person: { id: string; name: string }): SceneDraft {
  const name = person.name.trim()
  return {
    mode: 'roleplay',
    text: `我问「${name}」：“最近过得怎么样？要是愿意，能聊聊你这几天亲自做过的一件事吗？”`,
    source: { kind: 'person', id: person.id },
    dialogueTargetId: person.id,
  }
}

export function sceneObservationDraft(observation: { id: string; title: string; description?: string }): SceneDraft {
  const detail = observation.description?.trim()
  const sentenceEnd = detail && /[。.!?！？]$/.test(detail) ? '' : '。'
  return {
    mode: 'ask_gm',
    text: `我注意到「${observation.title.trim()}」${detail ? `：${detail}` : ''}${sentenceEnd}根据我目前知道的情况，这是什么？`,
    source: { kind: 'observation', id: observation.id },
  }
}

export function sceneContinuityDraft(matter: NonNullable<SceneContinuity['continuing_matters']>[number]): SceneDraft {
  const followup = matter.followup
  const people = matter.people ?? []
  const dialogueTarget = followup?.mode === 'roleplay' && people.length === 1 ? people[0] : undefined
  const mode = followup?.mode === 'roleplay' && !dialogueTarget ? 'ask_gm' : followup?.mode ?? 'ask_gm'
  const text = followup?.text.trim() || `关于「${matter.title.trim()}」，根据我已经知道的情况，还有什么可以了解或处理？`
  return {
    mode,
    text,
    source: { kind: matter.kind === 'local_observation' ? 'observation' : 'continuity', id: matter.id },
    ...(dialogueTarget ? {
      dialogueTargetId: dialogueTarget.id,
      dialogueContext: { kind: 'continuity' as const, id: matter.id },
    } : {}),
  }
}

export function sceneObservationFocusId(source: SceneDraftSource | null, preparedText: string, currentText: string, mode: string) {
  if (source?.kind !== 'observation' || mode !== 'ask_gm' || preparedText !== currentText) return undefined
  return source.id
}
