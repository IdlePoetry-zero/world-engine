import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())
const { PageRenderFailure } = await server.ssrLoadModule('/src/App.tsx')

test('play render fallback keeps the unsent draft available for copying and retry', () => {
  const html = renderToStaticMarkup(createElement(PageRenderFailure, {
    page: 'play',
    draft: '我想先去门口看看。',
    onDraftChange() {},
    onRetry() {},
    onLibrary() {},
  }))
  assert.match(html, /页面发生意外错误。输入仍保留在下面/)
  assert.match(html, /<textarea[^>]*>我想先去门口看看。<\/textarea>/)
  assert.match(html, /重新打开页面/)
  assert.match(html, /返回世界库/)
})
