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

const { exactRevisionText } = await server.ssrLoadModule('/src/revision.ts')

test('revision conversion preserves decimal strings and rejects rounded JS numbers', () => {
  assert.equal(exactRevisionText('9007199254740993'), '9007199254740993')
  assert.equal(exactRevisionText('9223372036854775807'), '9223372036854775807')
  assert.equal(exactRevisionText(42), '42')
  assert.equal(exactRevisionText(Number.MAX_SAFE_INTEGER + 1), null)
  assert.equal(exactRevisionText('01'), null)
  assert.equal(exactRevisionText('9223372036854775808'), null)
})
