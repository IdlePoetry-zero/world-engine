export type SearchableEditorEntity = {
  id: string
  name?: string | null
  kind?: string
  status?: string | null
}

export function filterEditorEntities<T extends SearchableEditorEntity>(entities: T[], query: string): T[] {
  const tokens = normalizeSearch(query).split(/\s+/).filter(Boolean)
  if (!tokens.length) return entities
  return entities.filter((entity) => {
    const haystack = normalizeSearch([entity.name, entity.id, entity.kind, entity.status].filter(Boolean).join(' '))
    return tokens.every((token) => haystack.includes(token))
  })
}

function normalizeSearch(value: string): string {
  return value.normalize('NFKC').toLocaleLowerCase()
}
