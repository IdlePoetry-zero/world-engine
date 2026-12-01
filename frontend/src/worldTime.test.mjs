import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { formatWorldRelativeTick, parseExactWorldTick } = await server.ssrLoadModule('/src/worldTime.ts')

test('natural world calendar keeps exact ticks and fails closed for rounded numbers', () => {
  assert.equal(parseExactWorldTick('9007199254740993'), 9007199254740993n)
  assert.equal(parseExactWorldTick(Number.MAX_SAFE_INTEGER + 1), null)
  assert.equal(formatWorldRelativeTick(parseExactWorldTick('0'), 86_400, 365), '世界历第 1 年第 1 日 00:00:00')
  assert.equal(formatWorldRelativeTick(parseExactWorldTick('86400'), 86_400, 365), '世界历第 1 年第 2 日 00:00:00')
})
