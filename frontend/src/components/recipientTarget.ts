export type RecipientCandidate = { id: string; name?: string | null }

/** Recognize a direct vocative or a name after a direct-address preposition, never an ordinary mention. */
export function explicitlyAddressedPerson(text: string, people: readonly RecipientCandidate[], currentId: string) {
  const message = text.trim()
  if (!message) return null
  for (const person of people) {
    if (person.id === currentId || typeof person.name !== 'string' || !person.name.trim()) continue
    const name = person.name.trim()
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const directPrefix = String.raw`(?:^|[\s，,。！？!?]|我)(?:向|对|給|给)\s*`
    const quotedDirect = new RegExp(`${directPrefix}[「“]${escaped}[」”]`)
    const unquotedDirect = new RegExp(String.raw`${directPrefix}${escaped}(?=$|[\s，,。！？!?：:])`)
    const vocative = new RegExp(String.raw`^${escaped}\s*[，,、:：]`)
    if (quotedDirect.test(message) || unquotedDirect.test(message) || vocative.test(message)) return person
  }
  return null
}
