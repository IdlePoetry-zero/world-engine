import type { CharacterEntity } from '../api/client'
import { initials } from '../utils'
import type { PlayScenePortraitEmotion, PlaySceneStage } from './PlaySceneTypes'

// Scene data can select checked-in basenames only; it cannot provide arbitrary URLs.
const sceneMedia = import.meta.glob<string>('../assets/scenes/*.{avif,jpg,jpeg,png,webp}', {
  eager: true,
  import: 'default',
  query: '?url',
})

const emotionLabels: Record<PlayScenePortraitEmotion, string> = {
  calm: '平静', joy: '欣喜', concern: '担忧', anger: '生气', surprise: '惊讶',
}

export function SceneStage({ stage, people }: { stage?: PlaySceneStage; people: Map<string, CharacterEntity> }) {
  const background = mediaSource(stage?.background)
  const portraits = (['left', 'center', 'right'] as const).flatMap((position) => {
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
