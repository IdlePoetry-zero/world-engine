import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { composeOpening } = await server.ssrLoadModule('/src/components/composeOpening.ts')

test('authoring a new opening preserves travel restrictions, consent scope and pack-owned clock category', () => {
  const places = [{ id: 'shore', name: '渡口' }, { id: 'bank', name: '对岸' }]
  const actors = [
    { id: 'traveler', name: '行人', place: 'shore', pursuit: '测绘河道' },
    { id: 'keeper', name: '守桥人', place: 'bank', pursuit: '' },
  ]
  const routes = [{ from: 'shore', to: 'bank', hours: 48, constraints: { is_open: false, access_tags: ['ferry.pass'] } }]
  const relation = { id: 'a2b', from: 'traveler', to: 'keeper', label: '旧识', trust: 15 }
  const { template } = composeOpening('河港', places, actors, routes, 'traveler', 'river',
    { title: '水位', consequence: '停渡', segments: 4, category: 'ecology_and_anomaly' }, [relation])
  const edge = template.scenario.entities[0].components.place.routes[0]
  assert.equal(edge.travel_ticks, 172800)
  assert.equal(edge.is_open, false)
  assert.deepEqual(edge.access_tags, ['ferry.pass'])
  assert.deepEqual(template.scenario.relations[0].visibility.subject_ids, [{ $entity: 'traveler' }, { $entity: 'keeper' }])
  assert.equal(template.living_world_profile.macro_clock.category, 'ecology_and_anomaly')
  assert.deepEqual(template.living_world_profile.life_pursuits, ['测绘河道'])
})

test('world constraints compile selected character aliases and omit blank rules', () => {
  const { template } = composeOpening('城市', [], [], [], 'p', 'city', undefined, [], [], undefined, [
    { text: '  保持单身  ', scope: 'entity', target_entity_id: 'mei', hard_guards: ['no_romance'] },
    { text: '   ' },
  ])
  assert.deepEqual(template.scenario.metadata.world_constraints, [
    { text: '保持单身', scope: 'entity', target_entity_id: { $entity: 'mei' }, hard_guards: ['no_romance'] },
  ])
})
