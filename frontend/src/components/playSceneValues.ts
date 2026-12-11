export function exactTick(value: unknown): bigint | null {
  if (typeof value === 'number') return Number.isSafeInteger(value) ? BigInt(value) : null
  return typeof value === 'string' && /^-?\d+$/.test(value) ? BigInt(value) : null
}

export function publicText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}
