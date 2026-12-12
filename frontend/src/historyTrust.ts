import type { HistoryEvent } from './api/client'

export type HistoryTrustKind = 'fact' | 'observation' | 'contract' | 'transfer' | 'communication' | 'inference' | 'authoring'

export function classifyHistoryEvent(event: HistoryEvent): HistoryTrustKind {
  const name = event.type.split('.').filter((segment) => !/^v\d+$/i.test(segment)).at(-1)?.toLowerCase() ?? event.type.toLowerCase()
  if (name === 'world_constraints_revised' || name === 'author_component_revised' || name.startsWith('author_')) return 'authoring'

  const fields = event.payload && typeof event.payload === 'object' && !Array.isArray(event.payload)
    ? event.payload as Record<string, unknown> : {}
  const record = fields.record && typeof fields.record === 'object' ? fields.record as Record<string, unknown> : {}
  const visibility = event.visibility?.policy?.toLowerCase() ?? ''
  const epistemicMarkers = [
    visibility, record.kind, record.epistemic_status, record.source_kind, record.acquisition_method,
    fields.record_kind, fields.knowledge_kind, fields.claim_kind, fields.epistemic_status,
  ].filter((value): value is string => typeof value === 'string').join(' ').toLowerCase()
  if (/(rumou?r|gossip|hearsay|belief|speculation|inference|unverified)/.test(name)
    || /(rumou?r|gossip|hearsay|belief|speculation|inference|unverified)/.test(epistemicMarkers)) return 'inference'
  if (/(direct_observation|firsthand|witness|observed|observation)/.test(epistemicMarkers)) return 'observation'
  if (name === 'knowledge_acquired') return 'inference'

  const hasReceipt = ['transfer_receipt', 'handoff_receipt', 'item_receipt'].some((key) => {
    const value = fields[key]
    return Boolean(value && typeof value === 'object')
  }) || ['receipt_kind', 'transfer_kind'].some((key) => {
    const value = fields[key]
    return typeof value === 'string' && /(item|resource|handoff|transfer)/i.test(value)
  })
  if (name === 'async_letter_changed') {
    if (fields.operation === 'pickup') return 'transfer'
    if (['send', 'read', 'reply'].includes(String(fields.operation))) return 'communication'
  }
  if (/(item|inventory|resource)_transfer|handoff|promise_item_returned|shipment_relief_distributed/.test(name) || hasReceipt) return 'transfer'
  if (name === 'private_gift_changed' && fields.operation === 'accept') return 'transfer'
  if (/(promise|contract|agreement|treaty|commitment|safe_conduct)/.test(name)) return 'contract'
  return 'fact'
}
