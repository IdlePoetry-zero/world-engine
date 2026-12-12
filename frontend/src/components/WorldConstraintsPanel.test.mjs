import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('../..', import.meta.url))
const require = createRequire(new URL('../../package.json', import.meta.url))
const React = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { WorldConstraintsPanel } = await server.ssrLoadModule('/src/components/WorldConstraintsPanel.tsx')
const { classifyHistoryEvent } = await server.ssrLoadModule('/src/historyTrust.ts')

test('unloaded world never flashes the previous branch rules', () => {
  assert.equal(renderToStaticMarkup(React.createElement(WorldConstraintsPanel, {
    worldId: 'world', branchId: 'other', onUpdated() {},
  })), '')
})

test('separate a report from a receipt, and proposed gifts from actual transfers', () => {
  const kind = (name, payload = {}) => classifyHistoryEvent({ type: `core.${name}.v1`, payload })
  assert.equal(kind('knowledge_acquired', { record: { kind: 'rumor' } }), 'inference')
  assert.equal(kind('knowledge_acquired', { record: { kind: 'direct_observation' } }), 'observation')
  assert.equal(kind('scene_changed', { record: { kind: 'belief' } }), 'inference')
  assert.equal(kind('private_gift_changed', { operation: 'decline' }), 'fact')
  assert.equal(kind('private_gift_changed', { operation: 'accept' }), 'transfer')
  assert.equal(kind('async_letter_changed', { operation: 'pickup' }), 'transfer')
  assert.equal(kind('async_letter_changed', { operation: 'send' }), 'communication')
  assert.equal(kind('async_letter_changed', { operation: 'read' }), 'communication')
  assert.equal(kind('promise_created'), 'contract')
  assert.equal(kind('promise_item_returned'), 'transfer')
  assert.equal(kind('world_constraints_revised'), 'authoring')
})
