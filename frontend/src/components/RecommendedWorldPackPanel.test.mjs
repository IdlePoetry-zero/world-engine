import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())

const { RecommendedWorldPackPanel } = await server.ssrLoadModule('/src/components/RecommendedWorldPackPanel.tsx')
const { api } = await server.ssrLoadModule('/src/api/client.ts')

const recommendation = {
  recommendation_id: 'gensokyo-collector',
  title: '幻想乡典藏版',
  description: '选择篇章和玩家身份。',
  pack_id: 'author.gensokyo-living-v4',
  version: '2.2.0',
  package_title: '东方幻想乡·活世界典藏版',
  can_import: true,
  blockers: [],
  story_openings: [
    {
      opening_id: 'scarlet-mist', title: '红雾异变', position: '红雾已遮住日照。', known_history: [],
      opening_state: { player_name: '旅人', place_name: null },
      player_profiles: [
        { profile_id: 'village-visitor', title: '人里来客', description: '访客。', food_requirement: 'opening' },
        { profile_id: 'food-independent', title: '不靠普通食物的妖怪', description: '无需普通食物。', food_requirement: 'not_required' },
      ],
    },
    {
      opening_id: 'late-spring', title: '春雪未歇', position: '本该开花的季节仍在下雪。', known_history: [],
      player_profiles: [],
    },
  ],
}

test('recommended panel offers direct entry without requiring a ZIP upload', () => {
  const markup = renderToStaticMarkup(createElement(RecommendedWorldPackPanel, {
    recommendation,
    loading: false,
    error: '',
    onRetry() {},
    onCreated() {},
  }))

  assert.match(markup, /幻想乡典藏版/)
  assert.match(markup, /选择章节并开始/)
  assert.doesNotMatch(markup, /type="file"/)
})

test('recommended pack API sends the selected chapter and identity without an archive upload', async () => {
  const originalFetch = globalThis.fetch
  const calls = []
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init })
    return new Response(JSON.stringify(calls.length === 1
      ? { items: [recommendation] }
      : { world_id: 'world', title: recommendation.package_title, active_branch_id: 'main', duplicate: false }), {
      status: calls.length === 1 ? 200 : 201,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    await api.listRecommendedWorldPacks()
    await api.importRecommendedWorldPack('gensokyo-collector', 'scarlet-mist', {
      profile_id: 'food-independent', name: '旅人',
    }, 'recommended-open-1')

    assert.match(calls[0].url, /\/packs\/recommended$/)
    assert.equal(calls[0].init.method, undefined)
    assert.match(calls[1].url, /\/packs\/recommended\/gensokyo-collector\/import$/)
    assert.equal(calls[1].init.method, 'POST')
    assert.deepEqual(JSON.parse(calls[1].init.body), {
      opening_id: 'scarlet-mist', player_setup: { profile_id: 'food-independent', name: '旅人' },
    })
    assert.equal(new Headers(calls[1].init.headers).get('Idempotency-Key'), 'recommended-open-1')
    assert.equal(new Headers(calls[1].init.headers).get('Content-Type'), 'application/json')
  } finally {
    globalThis.fetch = originalFetch
  }
})
