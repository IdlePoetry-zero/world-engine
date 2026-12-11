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
