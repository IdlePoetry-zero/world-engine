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
const { RoutineStudyReadback } = await server.ssrLoadModule('/src/components/RoutineStudyReadback.tsx')

test('routine study progress shows registered training events apart from routine text', () => {
  const html = renderToStaticMarkup(createElement(RoutineStudyReadback, {
    progress: {
      skill_id: 'skill.research',
      planned_sessions: 8,
      completed_sessions: 3,
      missed_sessions: 1,
      training_seconds: 5400,
      experience_gained: 27,
      next_study_tick: '79200',
    },
    daySeconds: 72_000,
    yearDays: 360,
  }))
  for (const text of ['实际学习训练进度', '研究', '3 / 8', '1', '1 小时 30 分钟', '+27',
    '世界历第 1 年第 2 日 02:00:00', '日常安排文字本身不计作已完成学习']) assert.ok(html.includes(text), text)
})
