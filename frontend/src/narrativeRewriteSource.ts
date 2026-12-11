import type { GameMessage, NarrativeRewrites } from './api/client'

const rewritableMessageKinds = new Set(['query', 'hypothetical', 'action', 'dialogue'])

export function narrativeRewriteSource(requestId: string, kind?: string, rewrites?: NarrativeRewrites): GameMessage['rewriteSource'] {
  return requestId && kind && rewritableMessageKinds.has(kind) ? { requestId, rewrites } : undefined
}
