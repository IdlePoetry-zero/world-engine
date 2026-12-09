import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())
const { LifeArrangementPanel } = await server.ssrLoadModule('/src/components/LifeArrangementPanel.tsx')

const job = {
  job_id: 'job-1', world_id: 'world-1', branch_id: 'branch-1', job_type: 'simulation.long_action',
  status: 'paused', committed_through_tick: '7200', created_at: '', updated_at: '', reason_code: 'combat_started',
  life_arrangement: {
    revision: 3,
    intent_text: '等候期间关注北门，遇到战斗时暂停。',
    goal_text: '等到联络消息。',
    routine_text: '每天查看公告栏。',
    report_topics: ['联络消息', '北门战况'],
    interrupt_conditions: [
      { kind: 'combat_started' },
      { kind: 'contact_arrives', contact_id: 'contact-id', contact_name: '沈青' },
    ],
  },
  life_arrangement_report: {
    status: 'paused', from_tick: '3600', through_tick: '7200', committed_ticks: '3600',
    entries: [
      { topic: '联络消息', outcome: 'matched', matches: [{ kind: 'message_received', tick: '5400', contact_name: '沈青', reference_id: 'private-id', summary: '沈青发来新消息；作业在收信时暂停。' }] },
      { topic: '北门战况', outcome: 'no_verified_receipt', summary: '此作业没有相应可核实回执。' },
    ],
  },
}

function render(value = job) {
  return renderToStaticMarkup(createElement(LifeArrangementPanel, {
    job: value,
    stateVersion: '9',
    daySeconds: 3600,
    yearDays: 360,
    contacts: [{ id: 'contact-id', name: '沈青', kind: 'character', status: 'active' }],
    onUpdated() {},
    onRefresh() {},
  }))
}

test('paused job exposes owner arrangement, a grounded receipt and an edit entry', () => {
  const html = render()
  for (const text of ['我的长期安排', '已暂停', '目标', '等到联络消息。', '日常安排',
    '每天查看公告栏。', '关注主题', '联络消息', '进入战斗', '沈青 · 联系人来访',
    '本次行动回执', '有可核对的暂停回执', '没有相应的可核对回执', '编辑暂停安排']) assert.ok(html.includes(text), text)
  assert.ok(!html.includes('private-id'))
  assert.ok(!html.includes('contact-id'))
})

test('completed jobs keep the report but do not expose paused editing', () => {
  const completed = { ...job, status: 'succeeded' }
  const html = render(completed)
  assert.ok(html.includes('本次行动回执'))
  assert.ok(!html.includes('编辑暂停安排'))
})
