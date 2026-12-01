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
const { LongActionDecisionPanel } = await server.ssrLoadModule('/src/components/LongActionDecisionPanel.tsx')

test('long action choice panel only renders backend supplied options and their effect summaries', () => {
  const html = renderToStaticMarkup(React.createElement(LongActionDecisionPanel, {
    decisions: [{ request_id: 'request-1', title: '选择方向', options: [{ option_id: 'north', label: '向北', effect_summary: '进入北侧路线' }] }],
    loading: false, loadError: null, busyKey: null, pendingChoice: null, actionError: null, onRetry() {}, onChoose() {},
  }))
  assert.match(html, /选择方向/)
  assert.match(html, /向北/)
  assert.match(html, /进入北侧路线/)
  assert.match(html, /仅显示后端返回/)
})
