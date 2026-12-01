import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createRequire } from 'node:module'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const frontendRequire = createRequire(new URL('../../package.json', import.meta.url))
const React = frontendRequire('react')
const { renderToStaticMarkup } = frontendRequire('react-dom/server')
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { EditorPage } = await server.ssrLoadModule('/src/pages/EditorPage.tsx')

test('author editor without a selected world renders the local empty state', () => {
  const html = renderToStaticMarkup(React.createElement(EditorPage, {
    world: null,
    branchId: null,
    onSelectWorld() {},
    onNotice() {},
  }))
  assert.match(html, /选择一个世界以查看档案/)
  assert.match(html, /作者权限校验/)
})
