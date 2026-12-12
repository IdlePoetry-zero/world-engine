import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { LibraryPage } = await server.ssrLoadModule('/src/pages/LibraryPage.tsx')

test('world card shows branch/update metadata and keeps player/location behind authorized expansion', () => {
  const html = renderToStaticMarkup(createElement(LibraryPage, {
    worlds: [{ world_id: 'w', title: '雾港', active_branch_id: 'b', active_branch_label: '旧桥之后', current_tick: '45', state_version: '8', status: 'active', last_updated_at: '2026-12-12T03:04:05Z' }],
    lastPlayedBranchIds: { w: 'b' },
    packs: [], loading: false, error: null, onSelect() {}, onCreate() {}, onRetry() {}, onRecommendedWorldCreated() {},
  }))
  assert.match(html, /旧桥之后/)
  assert.match(html, /世界时间 45/)
  assert.match(html, /继续上次游玩/)
  assert.match(html, /打开默认分支/)
  assert.match(html, /预览上次游玩分支/)
  assert.match(html, /aria-expanded="false"/)
  assert.doesNotMatch(html, /当前角色：|当前地点：/)
})
