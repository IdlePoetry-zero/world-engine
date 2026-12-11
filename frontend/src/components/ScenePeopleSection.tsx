import type { ReactNode } from 'react'
import { Icon } from './Icon'

export function ScenePeopleSection({ peopleCount, followupCount, people, followups, traveling }: {
  peopleCount: number
  followupCount: number
  people: ReactNode
  followups: ReactNode
  traveling: boolean
}) {
  return <div className="play-scene-return-groups">
    <section className="play-scene-return-group" aria-label="在场人物">
      <h3><Icon name="users" size={16} />在场人物 <small>{peopleCount}</small></h3>
      {peopleCount ? people : <p className="play-scene-empty">{traveling ? '旅途中暂时没有同场人物。' : '这里暂时没有其他可见人物。'}</p>}
    </section>
    <section className="play-scene-return-group" aria-label="可追问事项">
      <h3><Icon name="message" size={16} />可追问事项 <small>{followupCount}</small></h3>
      {followupCount ? followups : <p className="play-scene-empty">目前没有可追问事项。</p>}
    </section>
  </div>
}
