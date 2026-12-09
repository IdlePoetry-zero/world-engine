import type { SceneContinuity, SceneFollowup } from './api/client'

export type SceneDraftSource = { kind: 'opportunity' | 'investigation' | 'person' | 'followup' | 'observation' | 'continuity'; id: string }
export type SceneDraft = { mode: 'ask_gm' | 'roleplay' | 'action'; text: string; source?: SceneDraftSource }

export function sceneFollowupDraft(followup: SceneFollowup): SceneDraft {
  return { mode: 'roleplay', text: followup.question, source: { kind: 'followup', id: followup.id } }
}

export function scenePersonLifeQuestionDraft(person: { id: string; name: string }): SceneDraft {
  const name = person.name.trim()
  return {
    mode: 'roleplay',
    text: `我问「${name}」：“最近过得怎么样？要是愿意，能聊聊你这几天亲自做过的一件事吗？”`,
    source: { kind: 'person', id: person.id },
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
  const mode = followup?.mode ?? 'ask_gm'
  const text = followup?.text.trim() || `关于「${matter.title.trim()}」，根据我已经知道的情况，还有什么可以了解或处理？`
  return {
    mode,
    text,
    source: { kind: matter.kind === 'local_observation' ? 'observation' : 'continuity', id: matter.id },
  }
}

export function sceneObservationFocusId(source: SceneDraftSource | null, preparedText: string, currentText: string, mode: string) {
  if (source?.kind !== 'observation' || mode !== 'ask_gm' || preparedText !== currentText) return undefined
  return source.id
}
