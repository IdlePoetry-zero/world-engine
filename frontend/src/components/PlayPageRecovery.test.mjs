import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createRequire } from 'node:module'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const frontendRequire = createRequire(new URL('../../package.json', import.meta.url))
const React = frontendRequire('react')
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())

const { ApiError } = await server.ssrLoadModule('/src/api/client.ts')
const { canRestoreModelDraft, canEditFailedMessage, canRetryFailedMessageFromReceipt, conversationErrorCode, isBranchBusyConflict, MESSAGE_RECEIPT_AUTO_POLL_LIMIT, responseMessageId, shouldContinueMessageReceiptPolling, shouldAutoScrollConversation, upsertGameMessage } = await server.ssrLoadModule('/src/components/messageRecovery.ts')
const { RuntimeProfileStatus } = await server.ssrLoadModule('/src/components/RuntimeProfileStatus.tsx')
const { renderToStaticMarkup } = frontendRequire('react-dom/server')

test('pending message receipt polling has a finite automatic limit and can be resumed manually', () => {
  assert.equal(shouldContinueMessageReceiptPolling('running', 0), true)
  assert.equal(shouldContinueMessageReceiptPolling('running', MESSAGE_RECEIPT_AUTO_POLL_LIMIT - 1), true)
  assert.equal(shouldContinueMessageReceiptPolling('running', MESSAGE_RECEIPT_AUTO_POLL_LIMIT), false)
  assert.equal(shouldContinueMessageReceiptPolling('succeeded', 0), false)
  assert.equal(MESSAGE_RECEIPT_AUTO_POLL_LIMIT, 8)
})

test('only known recoverable failed receipts allow same-request retry', () => {
  const item = (error) => ({ request_id: 'request-1', text: '继续前行', status: 'failed', result: { error } })
  assert.equal(conversationErrorCode(item('STORAGE_BUSY')), 'STORAGE_BUSY')
  assert.equal(conversationErrorCode(item({ code: 'PROCESS_INTERRUPTED' })), 'PROCESS_INTERRUPTED')
  assert.equal(canRetryFailedMessageFromReceipt(item('STORAGE_BUSY')), true)
  assert.equal(canRetryFailedMessageFromReceipt(item({ code: 'PROCESS_INTERRUPTED' })), true)
  assert.equal(canRetryFailedMessageFromReceipt(item('BRANCH_BUSY')), false)
  assert.equal(canRetryFailedMessageFromReceipt({ ...item('STORAGE_BUSY'), status: 'running' }), false)
})

test('original text is editable only after a failed request is known to be safe', () => {
  assert.equal(canEditFailedMessage('failed', false), true)
  assert.equal(canEditFailedMessage('pending', false), false)
  assert.equal(canEditFailedMessage('failed', true), false)
})

test('branch busy is recognized only as the typed non-retryable 409 conflict', () => {
  assert.equal(isBranchBusyConflict(new ApiError(409, { code: 'BRANCH_BUSY', retryable: false })), true)
  assert.equal(isBranchBusyConflict(new ApiError(409, { code: 'STALE_VERSION', retryable: false })), false)
  assert.equal(isBranchBusyConflict(new ApiError(503, { code: 'BRANCH_BUSY', retryable: false })), false)
})

test('runtime profile failure renders a page-local retry action', () => {
  const markup = renderToStaticMarkup(React.createElement(RuntimeProfileStatus, {
    profile: null,
    loading: false,
    error: 'settings unavailable',
    onRetry() {},
  }))
  assert.match(markup, /发送已停用/)
  assert.match(markup, /settings unavailable/)
  assert.match(markup, /重试配置读取/)
  assert.match(markup, /role="status"/)
})

test('model failure restores the draft without unlocking an uncertain or committed turn', () => {
  for (const code of ['server', 'invalid_output', 'truncated', 'context_limit']) {
    assert.equal(canRestoreModelDraft(new ApiError(502, { code })), true)
  }
  assert.equal(canRestoreModelDraft(new ApiError(502, { code: 'server', committed_through_tick: '0' })), false)
  assert.equal(canRestoreModelDraft(new ApiError(502, { code: 'timeout' })), false)
  assert.equal(canRestoreModelDraft(new ApiError(409, { code: 'REQUEST_IN_PROGRESS' })), false)
  assert.equal(canRestoreModelDraft(new Error('disconnected')), false)
})


test('stream and command status receipts reconcile by request identity, not response text', () => {
  const first = { id: responseMessageId('request-1'), role: 'gm', content: '同一句话', source: 'api' }
  const reconciled = upsertGameMessage([first], { ...first, kind: 'query', worldEffect: false })
  assert.equal(reconciled.length, 1)
  assert.equal(reconciled[0].kind, 'query')
  const separate = upsertGameMessage(reconciled, { ...first, id: responseMessageId('request-2') })
  assert.equal(separate.length, 2)
  assert.equal(responseMessageId('request-1'), 'response-request-1')
})


test('conversation stays at the top of its empty state until there is a message to follow', () => {
  assert.equal(shouldAutoScrollConversation(0, true), false)
  assert.equal(shouldAutoScrollConversation(1, false), false)
  assert.equal(shouldAutoScrollConversation(1, true), true)
})
