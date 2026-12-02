import type { WorldPackAuthoringDraft } from '../api/client'

export type Place = { id: string; name: string }
export type Actor = {
  id: string
  name: string
  place: string
  pursuit: string
  tier?: 'core' | 'supporting' | 'background'
}
export type OpeningConstraint = {
  text: string
  scope?: 'global' | 'tier' | 'entity'
  target_entity_id?: string
  target_tier?: 'core' | 'supporting' | 'background'
  hard_guards?: Array<'no_death' | 'no_romance' | 'no_departure'>
}
export type RouteConstraints = {
  capacity?: number | null
  risk?: number | string
  access_tags?: string[]
  travel_modes?: string[]
  is_open?: boolean
}
export type Route = { from: string; to: string; hours: number; constraints?: RouteConstraints }
export type ClockDraft = { category?: string; title: string; consequence: string; segments: number }
export type OpeningRelation = { id: string; from: string; to: string; label: string; trust: number }
export type SourceCard = { alias: string; location: string; fileName: string; card: unknown }
export type SourceBook = { source: unknown; visibility: 'author_only' | 'public'; fileName: string }
const ref = (id: string) => ({ $entity: id })

export function composeOpening(
  title: string, places: Place[], actors: Actor[], routes: Route[], player: string, packId: string,
  clock?: ClockDraft, relations: OpeningRelation[] = [], cards: SourceCard[] = [], book?: SourceBook,
  constraints: OpeningConstraint[] = [],
): WorldPackAuthoringDraft {
  const pursuits = [...new Set(actors.map(actor => actor.pursuit.trim()).filter(Boolean))]
  const profile = pursuits.length || clock?.title.trim() ? {
    profile_id: packId,
    version: '1.0.0',
    life_pursuits: pursuits.length ? pursuits.slice(0, 48) : ['探索自己的兴趣'],
    ...(clock?.title.trim() ? { macro_clock: { ...clock, category: clock.category ?? 'culture_and_ideology' } } : {}),
  } : undefined

  const outgoing = new Map<string, object[]>()
  routes.forEach((route, index) => {
    const group = outgoing.get(route.from) ?? []
    group.push({
      ...route.constraints,
      alias: 'route-' + index,
      to_place_id: ref(route.to),
      travel_ticks: Math.round(route.hours * 3600),
    })
    outgoing.set(route.from, group)
  })

  const scenario = {
    player_id: ref(player),
    entities: [
      ...places.map(place => ({
        alias: place.id, name: place.name, kind: 'place',
        components: { place: { place_type: 'site', routes: outgoing.get(place.id) ?? [] } },
      })),
      ...actors.map(actor => {
        const innerState: Record<string, unknown> = {}
        if (actor.pursuit.trim()) innerState.life_pursuit = actor.pursuit.trim()
        if (actor.tier && actor.tier !== 'background') {
          innerState.simulation_tier = actor.tier
          innerState.home_location_id = ref(actor.place)
        }
        return {
          alias: actor.id, name: actor.name, kind: 'character', location_id: ref(actor.place),
          components: {
            capabilities: { grants: ['world.travel'] },
            ...(Object.keys(innerState).length ? { inner_state: innerState } : {}),
          },
        }
      }),
    ],
    ...(constraints.length ? {
      metadata: {
        world_constraints: constraints
          .filter(item => item.text.trim())
          .map(item => ({
            text: item.text.trim(),
            scope: item.scope ?? 'global',
            ...(item.scope === 'entity' && item.target_entity_id ? { target_entity_id: ref(item.target_entity_id) } : {}),
            ...(item.target_tier ? { target_tier: item.target_tier } : {}),
            ...(item.hard_guards?.length ? { hard_guards: item.hard_guards } : {}),
          })),
      },
    } : {}),
    relations: relations.map(relation => ({
      id: relation.id, from_id: ref(relation.from), to_id: ref(relation.to),
      label: relation.label, dimensions: { trust: relation.trust },
      visibility: { policy: 'subject_ids', subject_ids: [ref(relation.from), ref(relation.to)] },
    })),
    character_cards: cards.map(card => ({
      alias: card.alias, location_id: ref(card.location), card: card.card,
    })),
    ...(book ? { world_book_adapter: { source: book.source, visibility: book.visibility } } : {}),
  }
  return {
    manifest: { schema_version: '1.0', pack_id: packId, title, version: '1.0.0', engine_range: '*', license: 'UNLICENSED' },
    template: { ruleset_version: '1.0.0', ...(profile ? { living_world_profile: profile } : {}), scenario },
  }
}
