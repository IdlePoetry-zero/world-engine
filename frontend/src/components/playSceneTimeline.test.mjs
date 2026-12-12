import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { sceneContinuityView } = await server.ssrLoadModule('/src/components/playSceneTimeline.ts')

test('scene timeline keeps authorized diffs outside the capped visible-name lists', () => {
  const currentPeople = Array.from({ length: 24 }, (_, index) => ({ id: `person-${index}`, name: `Person ${index}` }))
  const view = sceneContinuityView({
    location_id: 'place',
    scene_comparison: {
      as_of_tick: '10', current_tick: '20', comparison_scope: ['visible_people', 'visible_items'],
      previously_visible_people: currentPeople, currently_visible_people: currentPeople,
      newly_visible_people: [{ id: 'person-new', name: 'New person' }], no_longer_visible_people: [],
      previously_visible_items: [], currently_visible_items: [], newly_visible_items: [], no_longer_visible_items: [],
    },
  }, 'place')

  assert.deepEqual(view?.comparison?.newlyVisiblePeople, [{ id: 'person-new', name: 'New person' }])
})

test('scene timeline reads bounded overflow counts for large changes', () => {
  const view = sceneContinuityView({
    location_id: 'place',
    scene_comparison: {
      as_of_tick: '10', current_tick: '20', comparison_scope: ['visible_people', 'visible_items'],
      newly_visible_people: Array.from({ length: 24 }, (_, index) => ({ id: `person-${index}`, name: `Person ${index}` })),
      no_longer_visible_people: [], newly_visible_items: [], no_longer_visible_items: [], changes: [],
      omitted_counts: { newly_visible_people: 3, private_items: 99 },
    },
  }, 'place')

  assert.deepEqual(view?.comparison?.omittedCounts, { newly_visible_people: 3 })
})
