import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { filterEditorEntities } = await server.ssrLoadModule('/src/editorEntitySearch.ts')

test('author entity search matches names, full IDs, kinds, statuses and combined tokens', () => {
  const entities = [
    { id: 'character-0a91', name: 'Ａｌｉｃｅ', kind: 'character', status: 'active' },
    { id: 'place-77', name: 'Glass Harbor', kind: 'place', status: 'active' },
    { id: 'org-31', name: 'Harbor Council', kind: 'organization', status: 'retired' },
  ]
  assert.deepEqual(filterEditorEntities(entities, ''), entities)
  assert.deepEqual(filterEditorEntities(entities, 'alice'), [entities[0]])
  assert.deepEqual(filterEditorEntities(entities, 'character-0a91'), [entities[0]])
  assert.deepEqual(filterEditorEntities(entities, 'harbor organization'), [entities[2]])
  assert.deepEqual(filterEditorEntities(entities, 'nothing'), [])
})
