import { ApiError, type ConversationItem, type GameMessage } from '../api/client'

export const MESSAGE_RECEIPT_AUTO_POLL_LIMIT = 8

export function shouldContinueMessageReceiptPolling(status: string, pollsUsed: number) {
  return status === 'running' && pollsUsed < MESSAGE_RECEIPT_AUTO_POLL_LIMIT
}

export function conversationErrorCode(item: ConversationItem) {
  const error = item.result?.error
  if (typeof error === 'string') return error
  if (error && typeof error === 'object' && typeof error.code === 'string') return error.code
  return undefined
}

export function canRetryFailedMessageFromReceipt(item: ConversationItem) {
  if (item.status !== 'failed') return false
  const code = conversationErrorCode(item)
  return code === 'PROCESS_INTERRUPTED' || code === 'STORAGE_BUSY'
}

export function canEditFailedMessage(delivery: string | undefined, hasUncertainRequest: boolean) {
  return delivery === 'failed' && !hasUncertainRequest
}

export function isBranchBusyConflict(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 409 && error.code === 'BRANCH_BUSY'
}

/** Restore text only for a definitive model failure, never for a lost receipt. */
export function canRestoreModelDraft(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.committed_through_tick != null) return false
  if (error.code === 'INVALID_DIALOGUE_REPLY') return true
  return error.status === 502 && ['invalid_output', 'truncated', 'server', 'context_limit'].includes(error.code ?? '')
}


/** One stable transcript key per logical request keeps stream and status receipts in the same turn. */
export function responseMessageId(requestId: string) {
  return `response-${requestId}`
}

export function upsertGameMessage(messages: GameMessage[], next: GameMessage) {
  const index = messages.findIndex((message) => message.id === next.id)
  if (index < 0) return [...messages, next]
  return messages.map((message, position) => position === index ? { ...message, ...next } : message)
}


export function shouldAutoScrollConversation(messageCount: number, followingLatestMessage: boolean): boolean {
  return messageCount > 0 && followingLatestMessage
}
