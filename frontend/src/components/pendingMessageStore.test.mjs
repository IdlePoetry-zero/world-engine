import assert from 'node:assert/strict'

import { after, test } from 'node:test'

import { createServer } from 'vite'

import { fileURLToPath } from 'node:url'



const root = fileURLToPath(new URL('../..', import.meta.url))

const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })

after(() => server.close())

const { clearPendingMessage, readPendingMessage, savePendingMessage, PENDING_MESSAGE_MAX_AGE_MS } = await server.ssrLoadModule('/src/components/pendingMessageStore.ts')



function memoryStorage() {

  const values = new Map()

  return {

    values,

    getItem(key) { return values.get(key) ?? null },

    setItem(key, value) { values.set(key, value) },

    removeItem(key) { values.delete(key) },

  }

}



const request = {

  request_id: 'request-1', world_id: 'world-1', branch_id: 'branch-1', session_id: 'session-1', actor_id: 'actor-1',

  expected_state_version: '12', mode: 'roleplay', text: '我问她最近怎样。',

  profile: { speed: 'balanced', depth: 'deep' }, dialogue_target_id: 'person-1',

}



test('stores only a scoped pending request and restores its exact idempotency identity', () => {

  const storage = memoryStorage()

  assert.equal(savePendingMessage(request, 'user-1', storage, 100), true)

  assert.deepEqual(readPendingMessage('user-1', 'world-1', 'branch-1', 'actor-1', 'session-1', storage, 200), request)

  assert.equal(readPendingMessage('user-1', 'world-2', 'branch-1', 'actor-1', 'session-1', storage, 200), null)

  assert.equal(readPendingMessage('user-1', 'world-1', 'branch-1', 'actor-2', 'session-1', storage, 200), null)
  assert.equal(readPendingMessage('user-2', 'world-1', 'branch-1', 'actor-1', 'session-1', storage, 200), null)

})



test('expires stale records, removes malformed payloads, and clears only the matching request', () => {

  const storage = memoryStorage()

  savePendingMessage(request, 'user-1', storage, 100)

  assert.equal(readPendingMessage('user-1', 'world-1', 'branch-1', 'actor-1', 'session-1', storage, 100 + PENDING_MESSAGE_MAX_AGE_MS + 1), null)

  assert.equal(storage.values.size, 0)

  savePendingMessage(request, 'user-1', storage, 100)

  assert.equal(clearPendingMessage('user-1', 'world-1', 'branch-1', 'another-request', storage), false)

  assert.equal(clearPendingMessage('user-1', 'world-1', 'branch-1', 'request-1', storage), true)

  storage.values.set('world-engine.pending-message.v1:user-1:world-1:branch-1', '{')

  assert.equal(readPendingMessage('user-1', 'world-1', 'branch-1', 'actor-1', 'session-1', storage, 200), null)

  assert.equal(storage.values.size, 0)

})
