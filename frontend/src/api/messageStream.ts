import { ApiError, type MessageRequest, type MessageResponse } from './client'

export async function postMessageStream(url: string, body: MessageRequest, progress: (size: number) => void, appendNarrative?: (text: string) => void, signal?: AbortSignal): Promise<MessageResponse> {
  const reply = await fetch(url, {
    method: 'POST', credentials: 'same-origin', body: JSON.stringify(body), signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', 'Idempotency-Key': body.request_id },
  })
  if (!reply.ok) {
    const envelope = await reply.json().catch(() => ({}))
    throw new ApiError(reply.status, envelope.error ?? {})
  }
  if (!reply.headers.get('content-type')?.includes('text/event-stream')) return reply.json()
  if (!reply.body) throw new Error('连接已关闭，请查询请求记录。')
  const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) throw new Error('回执尚未送达，请查询原请求记录。')
      buffer += value
      let match
      while ((match = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, match.index)
        buffer = buffer.slice(match.index + match[0].length)
        const type = /^event: (.+)$/m.exec(frame)?.[1]?.trim()
        const data = /^data: (.+)$/m.exec(frame)?.[1]
        if (!data) continue
        const decoded = JSON.parse(data)
        if (type === 'progress') progress(decoded.received_characters)
        if (type === 'narrative') appendNarrative?.(decoded.text)
        if (type === 'error') throw new ApiError(decoded.status, decoded.error)
        if (type === 'result') return decoded
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
