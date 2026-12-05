import type { SceneFollowup } from './api/client'

export type SceneDraftSource = { kind: 'opportunity' | 'investigation' | 'person' | 'followup'; id: string }
export type SceneDraft = { mode: 'ask_gm' | 'roleplay' | 'action'; text: string; source?: SceneDraftSource }

export function sceneFollowupDraft(followup: SceneFollowup): SceneDraft {
  return { mode: 'roleplay', text: followup.question, source: { kind: 'followup', id: followup.id } }
}
