import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { operationsApi } = await server.ssrLoadModule('/src/api/operations.ts')

test('physical attempt pages use limit/cursor and retain budget hold counts', async (t) => {
  const originalFetch = globalThis.fetch
  const calls = []
  t.after(() => { globalThis.fetch = originalFetch })
  globalThis.fetch = async (url) => {
    calls.push(String(url))
    const body = String(url).includes('/operations/budget')
      ? { mode: 'strict', amount: '2.50', currency: 'USD', spent: '0.30', reserved: '0.50', remaining: '1.70', unpriced_unknown_attempts: 1, other_currency_unknown_attempts: 2 }
      : { items: [], next_cursor: null, has_more: false }
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
  const page = await operationsApi.listAttempts('cursor /+ token', 17)
  const budget = await operationsApi.getBudget()
  assert.match(calls[0], /limit=17/)
  assert.match(calls[0], /cursor=cursor\+%2F%2B\+token/)
  assert.equal(page.has_more, false)
  assert.equal(budget.remaining, '1.70')
  assert.equal(budget.unpriced_unknown_attempts, 1)
  assert.equal(budget.other_currency_unknown_attempts, 2)
})

test('attempt reconciliation sends the explicit billed or not-billed attestation', async (t) => {
  const originalFetch = globalThis.fetch
  const calls = []
  t.after(() => { globalThis.fetch = originalFetch })
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init })
    return new Response(JSON.stringify({ attempt_id: 'a1', request_id: 'r1', role_task: 'dialogue', status: 'completed' }), {
      status: 200, headers: { 'Content-Type': 'application/json' },
    })
  }
  await operationsApi.reconcileAttempt('attempt/one', { result: 'billed', amount: '0.2500', currency: 'USD' })
  await operationsApi.reconcileAttempt('attempt-two', { result: 'not_billed' })
  assert.match(calls[0].url, /attempts\/attempt%2Fone\/reconcile/)
  assert.deepEqual(JSON.parse(calls[0].init.body), { result: 'billed', amount: '0.2500', currency: 'USD' })
  assert.deepEqual(JSON.parse(calls[1].init.body), { result: 'not_billed' })
  assert.ok(new Headers(calls[0].init.headers).get('Idempotency-Key'))
})
