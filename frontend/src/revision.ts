/** Return a lossless positive revision string or null when the source is imprecise. */
export function exactRevisionText(value: string | number): string | null {
  if (typeof value === 'string') {
    if (!/^[1-9][0-9]*$/.test(value)) return null
    try { return BigInt(value) <= 9_223_372_036_854_775_807n ? value : null } catch { return null }
  }
  return Number.isSafeInteger(value) && value > 0 ? String(value) : null
}
