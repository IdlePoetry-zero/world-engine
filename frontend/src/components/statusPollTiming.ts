export const STATUS_POLL_BASE_DELAY_MS = 1_500
export const STATUS_POLL_MAX_DELAY_MS = 12_000

export function nextStatusPollDelay(previousDelay: number, changed: boolean) {
  if (changed || previousDelay < STATUS_POLL_BASE_DELAY_MS) return STATUS_POLL_BASE_DELAY_MS
  return Math.min(previousDelay * 2, STATUS_POLL_MAX_DELAY_MS)
}
