import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { explicitlyAddressedPerson } = await server.ssrLoadModule('/src/components/recipientTarget.ts')

const people = [{ id: 'a', name: '阿夏' }, { id: 'b', name: '小林' }]
test('only explicit addressed phrasing proposes a change of dialogue recipient', () => {
  assert.equal(explicitlyAddressedPerson('我和小林聊起阿夏。', people, 'a'), null)
  assert.equal(explicitlyAddressedPerson('我向「小林」开口：“你好。”', people, 'a').id, 'b')
  assert.equal(explicitlyAddressedPerson('给小林：这句话是说给你的。', people, 'a').id, 'b')
  assert.equal(explicitlyAddressedPerson('向阿夏问好。', people, 'a'), null)
})


test('ordinary mentions do not redirect dialogue; vocatives do', () => {
  const people = [{ id: 'p1', name: '阿青' }, { id: 'p2', name: '林月' }]
  assert.equal(explicitlyAddressedPerson('我看到林月在远处。', people, 'p1'), null)
  assert.equal(explicitlyAddressedPerson('给我介绍一下林月的经历。', people, 'p1'), null)
  assert.equal(explicitlyAddressedPerson('林月，能告诉我路线吗？', people, 'p1')?.id, 'p2')
  assert.equal(explicitlyAddressedPerson('对「林月」说：请带路。', people, 'p1')?.id, 'p2')
  assert.equal(explicitlyAddressedPerson('阿青，请带路。', people, 'p1'), null)
})
