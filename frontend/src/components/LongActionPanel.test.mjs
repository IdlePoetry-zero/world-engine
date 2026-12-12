import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('../..', import.meta.url))
const require = createRequire(new URL('../../package.json', import.meta.url))
const React = require('react')
const { renderToStaticMarkup } = require('react-dom/server')
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { LongActionPanel } = await server.ssrLoadModule('/src/components/LongActionPanel.tsx')
const { SimulationProgressCard } = await server.ssrLoadModule('/src/components/SimulationProgressCard.tsx')
const values = await server.ssrLoadModule('/src/components/longActionValues.ts')

test('long action editor keeps character and world authorization separate before loading jobs', () => {
  const html = renderToStaticMarkup(React.createElement(LongActionPanel, {
    worldId: 'a', branchId: 'b', currentTick: '0', stateVersion: '0', profile: { speed: 'fast', depth: 'deep' },
    onRefresh() {}, onNotice() {}, daySeconds: 10000, yearDays: 30,
  }))
  assert.match(html, /时间推进与长行动/)
  assert.match(html, /aria-pressed="true"[^>]*>角色行动/)
  assert.match(html, /aria-pressed="false"[^>]*>全世界快进/)
  assert.match(html, /long-action-start" disabled/)
  assert.doesNotMatch(html, /我已了解所有人物/)
})

test('job readback keeps exact 64-bit ticks and distinguishes replan from resume', () => {
  const job = { job_type: 'simulation.long_action', status: 'paused', itinerary_requires_replan: true,
    started_tick: '9007199254740993', target_tick: '9007199254740995', committed_through_tick: '9007199254740994' }
  assert.equal(values.jobTickProgress(job).percent, 50)
  assert.equal(values.isBlockingOpenJob(job), false)
  assert.equal(values.isBlockingOpenJob({ ...job, itinerary_requires_replan: false }), true)
  assert.equal(values.jobTickProgress({ ...job, committed_through_tick: null }), null)
})

test('each worker phase includes the date and announced beat counts', () => {
  for (const [stage, label] of Object.entries({
    waiting_model_decision: '等待模型决策', replaying: '重放', waiting_player_authorization: '等待玩家授权',
  })) {
    const html = renderToStaticMarkup(React.createElement(SimulationProgressCard, {
      progress: { current_tick: '20000', current_date: '第 3 天', processed_beats: 3, pending_beats: 2, stage },
    }))
    assert.ok(html.includes(label))
    assert.match(html, /第 3 天/)
    assert.match(html, /已处理 3 个节拍，尚有 2 个待处理/)
  }
})


test('single-leg travel interruption requires a new route and cannot be resumed directly', () => {
  const job = { job_type: 'simulation.long_action', status: 'paused', reason_code: 'route_hazard', travel_replan_required: true }
  assert.equal(values.isNonresumableTravelPause(job), true)
  assert.equal(values.canResumeJob(job), false)
  assert.equal(values.isBlockingOpenJob(job), true)
  assert.match(values.singleLegTravelReplanGuidance(job), /已折返/)
  assert.match(values.singleLegTravelReplanGuidance(job), /世界时间和角色伤势都会保留/)
  assert.match(values.singleLegTravelReplanGuidance(job), /不会自动重走/)
  const itinerary = { ...job, travel_replan_required: false, itinerary_requires_replan: true }
  assert.equal(values.isNonresumableTravelPause(itinerary), false)
  assert.equal(values.canResumeJob(itinerary), false)
})


test('chat job status is tracked alongside a manually selected job and can recover outside the jobs list', () => {
  const selected = { job_id: 'manual-job', status: 'running' }
  assert.deepEqual(values.jobStatusPollTargets(selected, 'chat-job', 'queued'), ['manual-job', 'chat-job'])
  assert.deepEqual(values.jobStatusPollTargets(selected, 'chat-job', null), ['manual-job', 'chat-job'])
  assert.deepEqual(values.jobStatusPollTargets({ job_id: 'chat-job', status: 'running' }, 'chat-job', 'running'), ['chat-job'])
  assert.deepEqual(values.jobStatusPollTargets(selected, 'chat-job', 'succeeded'), ['manual-job'])
})

test('a chat job fetched by ID is merged when the branch jobs list is stale', () => {
  const listed = [{ job_id: 'old-job', job_type: 'simulation.long_action', status: 'succeeded', updated_at: '2026-12-12T00:00:00Z' }]
  const fetched = { job_id: 'chat-job', job_type: 'simulation.long_action', status: 'succeeded', updated_at: '2026-12-12T00:01:00Z' }
  const merged = values.mergeTrackedProgressJob(listed, 'chat-job', fetched)
  assert.deepEqual(merged.map((job) => job.job_id), ['chat-job', 'old-job'])
  assert.equal(values.mergeTrackedProgressJob(listed, 'different-job', fetched).length, 1)
})
