import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { clearLastPlayedBranch, readLastPlayedBranch, saveLastPlayedBranch } = await server.ssrLoadModule('/src/lastPlayedBranchStore.ts')

test('last-played branch choices are isolated by principal and world', () => {
  const values = new Map()
  const previous = globalThis.window
  globalThis.window = { localStorage: {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  } }
  try {
    saveLastPlayedBranch('user-a', 'world-a', 'branch-b')
    saveLastPlayedBranch('user-a', 'world-b', 'branch-c')
    saveLastPlayedBranch('user-b', 'world-a', 'branch-d')
    assert.equal(readLastPlayedBranch('user-a', 'world-a'), 'branch-b')
    assert.equal(readLastPlayedBranch('user-a', 'world-b'), 'branch-c')
    assert.equal(readLastPlayedBranch('user-b', 'world-a'), 'branch-d')
    clearLastPlayedBranch('user-a', 'world-a')
    assert.equal(readLastPlayedBranch('user-a', 'world-a'), null)
    assert.equal(readLastPlayedBranch('user-b', 'world-a'), 'branch-d')
  } finally {
    if (previous === undefined) delete globalThis.window
    else globalThis.window = previous
  }
})
