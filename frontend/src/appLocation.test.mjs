import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())
const { parseAppLocation, serializeAppLocation } = await server.ssrLoadModule('/src/appLocation.ts')

test('URL state restores page, world and branch and ignores unsupported pages', () => {
  assert.deepEqual(parseAppLocation('?page=history&world=world-1&branch=branch-3'), {
    page: 'history', worldId: 'world-1', branchId: 'branch-3',
  })
  assert.deepEqual(parseAppLocation('?page=not-a-page&world=world-1&branch=branch-3'), {
    page: 'library', worldId: 'world-1', branchId: 'branch-3',
  })
  assert.deepEqual(parseAppLocation('?page=play&branch=orphan'), {
    page: 'play', worldId: null, branchId: null,
  })
})

test('URL serialization preserves the current path, unrelated query and fragment', () => {
  assert.equal(serializeAppLocation({ page: 'play', worldId: 'world 1', branchId: 'branch-2' }, 'http://localhost/game?theme=dark#scene'),
    '/game?theme=dark&page=play&world=world+1&branch=branch-2#scene')
  assert.equal(serializeAppLocation({ page: 'library', worldId: null, branchId: 'ignored' }, 'http://localhost/?page=play&branch=stale'), '/')
})
