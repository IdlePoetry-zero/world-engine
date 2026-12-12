import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { STATUS_POLL_BASE_DELAY_MS, STATUS_POLL_MAX_DELAY_MS, nextStatusPollDelay } = await server.ssrLoadModule('/src/components/statusPollTiming.ts')

test('status refreshes begin promptly, back off when unchanged, and reset on progress', () => {
  assert.equal(nextStatusPollDelay(0, false), STATUS_POLL_BASE_DELAY_MS)
  assert.equal(nextStatusPollDelay(STATUS_POLL_BASE_DELAY_MS, false), 3_000)
  assert.equal(nextStatusPollDelay(6_000, true), STATUS_POLL_BASE_DELAY_MS)
  assert.equal(nextStatusPollDelay(STATUS_POLL_MAX_DELAY_MS, false), STATUS_POLL_MAX_DELAY_MS)
})
