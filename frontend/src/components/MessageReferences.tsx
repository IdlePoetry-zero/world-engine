import type { CharacterEntity, MarketOfferQuote, OwnPromise, WorldState } from '../api/client'
import { Icon } from './Icon'

export function MessageReferences({ knowledge, references, entities, promises, marketOffers }: {
  knowledge: WorldState['knowledge']
  references?: string[]
  entities: Record<string, CharacterEntity>
  promises: OwnPromise[]
  marketOffers: MarketOfferQuote[]
}) {
  if (!Array.isArray(references)) return null
  const promiseIds = new Set(promises.flatMap((promise) =>
    typeof promise.promise_id === 'string' && promise.promise_id ? [promise.promise_id] : [],
  ))
  const marketById = new Map(marketOffers.map((offer) => [offer.listing_id, offer]))
  const chips: { id: string; kind: 'entity' | 'promise' | 'market' | 'memory'; label: string }[] = []
  for (const id of references) {
    if (typeof id !== 'string' || !id) continue
    const entity = entities[id]
    if (entity) chips.push({ id, kind: 'entity', label: entity.name || `实体 ${id.slice(0, 8)}` })
    else if (promiseIds.has(id)) chips.push({ id, kind: 'promise', label: '归还承诺' })
    else {
      const offer = marketById.get(id)
      if (offer) chips.push({ id, kind: 'market', label: `市场挂牌 · ${offer.resource_id}` })
      else {
        const record = knowledge.find((item) => item.id === id)
        if (record) chips.push({ id, kind: 'memory', label: record.summary || record.claim })
      }
    }
  }
  if (!chips.length) return null
  const hasEntity = chips.some((chip) => chip.kind === 'entity')
  const nonEntityKinds = new Set(chips.filter((chip) => chip.kind !== 'entity').map((chip) => chip.kind))
  const groupLabel = nonEntityKinds.size > 1 || hasEntity && nonEntityKinds.size > 0
    ? '关联记录'
    : chips[0].kind === 'promise' ? '归还承诺' : chips[0].kind === 'market' ? '市场挂牌' : chips[0].kind === 'memory' ? '已知来源' : '关联实体'
  return <details className="message-receipt"><summary>{groupLabel} · {chips.length}</summary>
    <div className="message-references" role="group" aria-label={groupLabel}>
      {chips.map((chip) => <span className="message-reference" key={`${chip.kind}-${chip.id}`}>
        <Icon name={chip.kind === 'entity' ? 'users' : chip.kind === 'market' ? 'box' : 'book'} size={11} />{chip.label}
      </span>)}
    </div>
  </details>
}
