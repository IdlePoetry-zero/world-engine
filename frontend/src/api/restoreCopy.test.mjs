import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { confirmRestore } = await server.ssrLoadModule('/src/api/operations.ts')

test('restore-copy id header is optional and returned ticks are preserved', async (t) => {
  const originalFetch = globalThis.fetch
  const calls = []
  t.after(() => { globalThis.fetch = originalFetch })
  globalThis.fetch = async (_url, init) => {
    calls.push(init)
    return new Response(JSON.stringify({ data_directory: 'copy', duplicate: true, original_tick: '12', existing_tick: '27' }), {
      status: 201, headers: { 'Content-Type': 'application/json' },
    })
  }
  const archive = new Blob(['backup'], { type: 'application/zip' })
  const first = await confirmRestore(archive, 'preview')
  const retry = await confirmRestore(archive, 'preview', undefined, 'stable-copy-id')
  const firstHeaders = new Headers(calls[0].headers)
  const retryHeaders = new Headers(calls[1].headers)
  assert.equal(firstHeaders.get('Restore-Copy-Id'), null)
  assert.equal(retryHeaders.get('Restore-Copy-Id'), 'stable-copy-id')
  assert.equal(retry.duplicate, true)
  assert.equal(retry.original_tick, '12')
  assert.equal(retry.existing_tick, '27')
  assert.equal(first.duplicate, true)
})
