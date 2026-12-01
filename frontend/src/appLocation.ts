export type AppPage = 'library' | 'play' | 'world' | 'history' | 'operations'

export type AppLocation = {
  page: AppPage
  worldId: string | null
  branchId: string | null
}

const pages = new Set<AppPage>(['library', 'play', 'world', 'history', 'operations'])

export function parseAppLocation(search: string): AppLocation {
  const query = new URLSearchParams(search)
  const pageValue = query.get('page')
  const page = pageValue && pages.has(pageValue as AppPage) ? pageValue as AppPage : 'library'
  const worldId = nonEmpty(query.get('world'))
  const branchId = worldId ? nonEmpty(query.get('branch')) : null
  return { page, worldId, branchId }
}

export function serializeAppLocation(location: AppLocation, currentHref: string): string {
  const url = new URL(currentHref)
  url.searchParams.delete('page')
  url.searchParams.delete('world')
  url.searchParams.delete('branch')
  if (location.page !== 'library') url.searchParams.set('page', location.page)
  if (location.worldId) url.searchParams.set('world', location.worldId)
  if (location.worldId && location.branchId) url.searchParams.set('branch', location.branchId)
  return `${url.pathname}${url.search}${url.hash}`
}

function nonEmpty(value: string | null): string | null {
  const trimmed = value?.trim()
  return trimmed ? trimmed : null
}
