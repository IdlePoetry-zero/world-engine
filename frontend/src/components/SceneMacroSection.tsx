import { Icon } from './Icon'
import type { MacroStateView } from './playSceneProjection'

export function SceneMacroSection({ macro, formatDate }: {
  macro: MacroStateView
  formatDate: (value: unknown) => string | undefined
}) {
  return <section className="play-scene-section play-scene-macro" aria-label="地区变化">
    <h3><Icon name="spark" size={16} />地区变化</h3>
    {macro.metrics.length > 0 && <dl className="play-scene-macro-metrics">
      {macro.metrics.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}/100</dd></div>)}
    </dl>}
    {macro.activePulses.length > 0 && <div className="play-scene-macro-list"><strong>当下脉动</strong><div className="play-scene-list">
      {macro.activePulses.map((pulse, index) => <article key={`${pulse.text}:${index}`} className="play-scene-macro-entry">
        <span>{pulse.text}</span>{pulse.mood_hint && <small>{pulse.mood_hint}</small>}
      </article>)}
    </div></div>}
    {macro.localRumors.length > 0 && <div className="play-scene-macro-list"><strong>街头流言</strong><div className="play-scene-list">
      {macro.localRumors.map((rumor, index) => <article key={`${rumor.text}:${index}`} className="play-scene-macro-entry">
        <span>{rumor.text}</span>{rumor.carried_from_elsewhere && <small>外地传来</small>}{formatDate(rumor.updated_tick) && <small>{formatDate(rumor.updated_tick)}</small>}
      </article>)}
    </div></div>}
    {macro.orgStances.length > 0 && <div className="play-scene-macro-list"><strong>本地组织动向</strong><div className="play-scene-list">
      {macro.orgStances.map((stance, index) => <article key={`${stance.org_name}:${index}`} className="play-scene-macro-entry">
        <strong>{stance.org_name}</strong><span>{stance.summary}</span>{stance.clockTitle && <small>相关进程 · {stance.clockTitle}</small>}
        {formatDate(stance.updated_tick) && <small>{formatDate(stance.updated_tick)}</small>}
      </article>)}
    </div></div>}
    {macro.clocks.length > 0 && <div className="play-scene-macro-list"><strong>进行中的进程</strong><div className="play-scene-list">
      {macro.clocks.map((clock, index) => <article key={`${clock.title}:${index}`} className="play-scene-macro-entry">
        <strong>{clock.title}</strong><span>{clock.category ? `${macroClockCategoryLabels[clock.category] ?? clock.category} · ` : ''}进度 {clock.progress}/{clock.segments}</span>
      </article>)}
    </div></div>}
    {macro.worldScars.length > 0 && <div className="play-scene-macro-list"><strong>已留下的世界伤痕</strong><div className="play-scene-list">
      {macro.worldScars.map((scar, index) => <article key={`${scar.title}:${index}`} className="play-scene-macro-entry">
        <strong>{scar.title}</strong><span>{scar.summary}</span>{formatDate(scar.applied_tick) && <small>{formatDate(scar.applied_tick)}</small>}
      </article>)}
    </div></div>}
  </section>
}

const macroClockCategoryLabels: Record<string, string> = {
  economy: '经济', order_and_security: '秩序与安全', faction_power: '派系势力',
  culture_and_ideology: '文化与理念', ecology_and_anomaly: '生态与异象', infrastructure: '基础设施',
}
