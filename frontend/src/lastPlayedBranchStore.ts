const PREFIX = 'world-engine:last-played-branch:v1:'

function storageKey(principalId: string, worldId: string) {
  return `${PREFIX}${encodeURIComponent(principalId)}:${encodeURIComponent(worldId)}`
}

export function readLastPlayedBranch(principalId: string | null | undefined, worldId: string) {
  if (!principalId || !worldId || typeof window === 'undefined') return null
  try {
    const value = window.localStorage.getItem(storageKey(principalId, worldId))
    return value && value.length <= 120 ? value : null
  } catch { return null }
}

export function saveLastPlayedBranch(principalId: string | null | undefined, worldId: string, branchId: string) {
  if (!principalId || !worldId || !branchId || branchId.length > 120 || typeof window === 'undefined') return
  try { window.localStorage.setItem(storageKey(principalId, worldId), branchId) } catch { /* branch choice remains in this session */ }
}

export function clearLastPlayedBranch(principalId: string | null | undefined, worldId: string) {
  if (!principalId || !worldId || typeof window === 'undefined') return
  try { window.localStorage.removeItem(storageKey(principalId, worldId)) } catch { /* storage is optional */ }
}
