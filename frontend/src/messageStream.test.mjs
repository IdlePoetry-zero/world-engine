import assert from 'node:assert/strict'
import { test, after } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { postMessageStream } = await server.ssrLoadModule('/src/api/messageStream.ts')

test('split UTF-8 and CRLF frames retain the original request ID and verified narrative', async t => {
  const content = '桥修好了。'
  const bytes = new TextEncoder().encode([
    'event: progress', 'data: {"received_characters":17}', '',
    'event: receipt', 'data: {"world_effect":false}', '',
    'event: narrative', 'data: ' + JSON.stringify({ text: content }), '',
    'event: result', 'data: ' + JSON.stringify({ content, world_effect: false }), '', '',
  ].join('\r\n'))
  t.mock.method(globalThis, 'fetch', async (_url, init) => {
    assert.equal(init.headers['Idempotency-Key'], 'request-a')
    return new Response(new ReadableStream({
      start(controller) {
        for (const value of bytes) controller.enqueue(Uint8Array.of(value))
        controller.close()
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } })
  })
  const progress = [], prose = []
  const result = await postMessageStream('/messages', { request_id: 'request-a' }, n => progress.push(n), s => prose.push(s))
  assert.deepEqual(progress, [17])
  assert.deepEqual(prose, [content])
  assert.equal(result.content, content)
})

test('a cancelled GM query terminates its fetch while retaining its request identity', async t => {
  const controller = new AbortController()
  let calls = 0
  t.mock.method(globalThis, 'fetch', (_url, init) => {
    calls++
    assert.equal(init.headers['Idempotency-Key'], 'question')
    return new Promise((_resolve, reject) => init.signal.addEventListener('abort', () => reject(init.signal.reason), { once: true }))
  })
  const pending = postMessageStream('/messages', { request_id: 'question' }, () => {}, undefined, controller.signal)
  controller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  assert.equal(calls, 1)
})
