import { useState } from 'react'

export type Unit = 'second' | 'hour' | 'day' | 'year'

export function useLongActionDurationForm(currentTick: string, daySeconds?: number, yearDays?: number) {
  const [duration, setDuration] = useState('1')
  const [additionalDays, setAdditionalDays] = useState('0')
  const [unit, setUnit] = useState<Unit>('hour')
  const hasWorldDayLength = Number.isSafeInteger(daySeconds) && (daySeconds ?? 0) > 0
  const dayLength = hasWorldDayLength ? daySeconds! : 0
  const hasWorldCalendar = hasWorldDayLength && Number.isSafeInteger(yearDays) && (yearDays ?? 0) > 0
  const yearLength = hasWorldCalendar ? yearDays! : 0
  const amount = Number(duration)
  const additionalDayAmount = Number(additionalDays)
  const amountMaximum = unit === 'year' ? 600 : unit === 'second' ? 31_536_000 : 3_650
  const amountValid = Number.isSafeInteger(amount)
    && (unit === 'year' ? amount >= 0 : amount >= 1)
    && amount <= amountMaximum
  const requestedCalendarDays = unit === 'year'
    ? amount * yearLength + additionalDayAmount
    : unit === 'day' ? amount : null
  const additionalDaysValid = unit !== 'year' || (
    Number.isSafeInteger(additionalDayAmount)
    && additionalDayAmount >= 0
    && additionalDayAmount < yearLength
    && requestedCalendarDays !== null
    && requestedCalendarDays <= 600 * yearLength
  )
  const durationSeconds = unit === 'year'
    ? (amount * yearLength + additionalDayAmount) * dayLength
    : amount * (unit === 'second' ? 1 : unit === 'hour' ? 3_600 : dayLength)
  const hasSafeDuration = Number.isSafeInteger(durationSeconds) && durationSeconds > 0
  const baseTick = parseTick(currentTick)
  const targetTickPreview = hasSafeDuration && baseTick !== null ? baseTick + BigInt(durationSeconds) : null
  const tickInRange = targetTickPreview !== null
    && targetTickPreview >= -(1n << 63n) && targetTickPreview <= (1n << 63n) - 1n
  const validDuration = amountValid && additionalDaysValid && hasSafeDuration && baseTick !== null && tickInRange
    && (unit === 'hour' || unit === 'second' || hasWorldDayLength)
    && (unit !== 'year' || hasWorldCalendar)
  const durationErrorMessage = durationError({
    unit, amount, additionalDayAmount, yearLength, hasWorldCalendar, hasWorldDayLength,
    baseTick, targetTickPreview, tickInRange,
  })

  return {
    duration, setDuration, additionalDays, setAdditionalDays, unit, setUnit,
    amountMaximum, amount, additionalDayAmount, hasWorldDayLength, hasWorldCalendar,
    dayLength, yearLength, hasSafeDuration, baseTick, targetTickPreview,
    tickInRange, durationSeconds, validDuration, durationErrorMessage,
  }
}

function parseTick(value: string | null | undefined): bigint | null {
  return value && /^-?\d+$/.test(value) ? BigInt(value) : null
}

function durationError(input: {
  unit: Unit
  amount: number
  additionalDayAmount: number
  yearLength: number
  hasWorldCalendar: boolean
  hasWorldDayLength: boolean
  baseTick: bigint | null
  targetTickPreview: bigint | null
  tickInRange: boolean
}): string {
  if (input.unit === 'year' && !input.hasWorldCalendar) return '当前世界未提供有效日历配置'
  if (input.unit === 'day' && !input.hasWorldDayLength) return '当前世界未提供日长'
  if (!Number.isSafeInteger(input.amount) || input.amount < (input.unit === 'year' ? 0 : 1)) return '请输入有效时长'
  if (input.unit === 'year' && input.amount > 600) return '日历年最多为 600 年'
  if (input.unit === 'year' && (!Number.isSafeInteger(input.additionalDayAmount) || input.additionalDayAmount < 0 || input.additionalDayAmount >= input.yearLength)) return '附加日历日必须小于一年'
  if (input.unit === 'year' && input.amount * input.yearLength + input.additionalDayAmount > 600 * input.yearLength) return '日历年最多为 600 年'
  if (input.baseTick === null) return '无法读取当前世界时钟'
  if (input.targetTickPreview !== null && !input.tickInRange) return '目标 tick 超出有符号 64 位范围'
  return '时长超出安全范围'
}
