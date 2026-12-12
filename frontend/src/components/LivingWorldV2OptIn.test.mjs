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

const { CreateWorldDialog } = await server.ssrLoadModule('/src/components/CreateWorldDialog.tsx')
const { WorldPackImport } = await server.ssrLoadModule('/src/components/WorldPackImport.tsx')
const { api } = await server.ssrLoadModule('/src/api/client.ts')

function checkbox(html, id) {
  return html.match(new RegExp(`<input\\b(?=[^>]*\\bid="${id}")[^>]*>`))?.[0]
}

test('both new-world entry points show Living World v2 unchecked by default', () => {
  const createMarkup = renderToStaticMarkup(createElement(CreateWorldDialog, {
    packs: [{ pack_id: 'sample', title: '示例世界', version: '1.0.0' }],
    packStatus: 'ready',
    onRetryPacks() {},
    onClose() {},
    onSubmit: async () => {},
  }))
  const importMarkup = renderToStaticMarkup(createElement(WorldPackImport, {
    connecting: false,
    onImported() {},
  }))
  const createToggle = checkbox(createMarkup, 'living-world-v2-create')
  const importToggle = checkbox(importMarkup, 'living-world-v2-import')

  assert.ok(createToggle)
  assert.ok(importToggle)
  assert.doesNotMatch(createToggle, /\bchecked\b/)
  assert.doesNotMatch(importToggle, /\bchecked\b/)
  assert.match(createMarkup, /默认关闭。启用后，本新世界会加入 Living World v2 的人物日程与地区长期演化策略。/)
  assert.match(importMarkup, /此选项只影响确认导入后的新世界，不参与兼容性预览。/)
})

test('world creation omits the flag when off and sends true when opted in', async () => {
  const originalFetch = globalThis.fetch
  const calls = []
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init })
    return new Response(JSON.stringify({ world_id: 'world', title: '新世界' }), {
      status: 201,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    const draft = { pack_id: 'sample', title: '新世界', player_name: '行者' }
    await api.createWorld(draft, 'create-off')
    await api.createWorld({ ...draft, enable_living_world_v2: false }, 'create-false')
    await api.createWorld({ ...draft, enable_living_world_v2: true }, 'create-on')

    assert.equal(Object.hasOwn(JSON.parse(calls[0].init.body), 'enable_living_world_v2'), false)
    assert.equal(Object.hasOwn(JSON.parse(calls[1].init.body), 'enable_living_world_v2'), false)
    assert.equal(JSON.parse(calls[2].init.body).enable_living_world_v2, true)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('world-pack preview stays unchanged and final import sends the opt-in header only when enabled', async () => {
  const originalFetch = globalThis.fetch
  const calls = []
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init })
    return new Response(JSON.stringify({}), {
      status: String(url).endsWith('/packs/import/preview') ? 200 : 201,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    const archive = new Blob(['world pack bytes'], { type: 'application/zip' })
    await api.previewWorldPack(archive, new AbortController().signal)
    await api.importWorldPack(archive, 'digest', 'import-off')
    await api.importWorldPack(archive, 'digest', 'import-on', undefined, undefined, true)

    assert.equal(new Headers(calls[0].init.headers).get('X-Enable-Living-World-V2'), null)
    assert.equal(new Headers(calls[1].init.headers).get('X-Enable-Living-World-V2'), null)
    assert.equal(new Headers(calls[2].init.headers).get('X-Enable-Living-World-V2'), 'true')
    assert.match(calls[0].url, /\/packs\/import\/preview$/)
    assert.match(calls[1].url, /\/packs\/import$/)
  } finally {
    globalThis.fetch = originalFetch
  }
})


test('new-world defaults follow the catalog recommendation and show supplied mechanisms', () => {
  const markup = renderToStaticMarkup(createElement(CreateWorldDialog, {
    packs: [{ pack_id: 'sample', title: '示例世界', version: '1.0.0',
      available_versions: ['1.2.0', '1.3.0'], recommended_version: '1.2.0',
      simulation_profiles: { '1.2.0': { standing_reviews: true, ambient: false, organization_reviews: true } } }],
    packStatus: 'ready', onRetryPacks() {}, onClose() {}, onSubmit: async () => {},
  }))
  const selector = markup.match(/<select id="pack-version"[\s\S]*?<\/select>/)?.[0] ?? ''
  assert.match(selector, /<option value="1\.2\.0" selected="">推荐版本 · v1\.2\.0<\/option>/)
  assert.match(markup, /包含角色目标定期复审/)
  assert.match(markup, /不登记地区环境事件策略/)
  assert.match(markup, /包含机构目标复审/)
})
