import { Icon } from './Icon'
import type { PlayerStatusView } from './playSceneProjection'

export function ScenePlayerStatus({ playerStatus }: { playerStatus: PlayerStatusView }) {
  return <details className="play-scene-player-status">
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
  </details>
}
