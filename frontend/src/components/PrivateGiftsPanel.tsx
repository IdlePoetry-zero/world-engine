import type { CharacterEntity, SceneRecordAction } from '../api/client'
import { exactRevisionText } from '../revision'
import { Icon } from './Icon'
type OwnPrivateGiftView = {
  gift_id: string
  giver_id: string
  recipient_id: string
  place_id: string
  resource_id: string
  quantity: string
  offered_tick: string | number
  expires_at_tick: string | number
  revision: string | number
  status: 'pending' | 'accepted' | 'declined' | 'withdrawn'
  resolved_tick: string | number | null
  can_accept: boolean
  can_decline: boolean
  can_withdraw: boolean
  can_request_reply: boolean
}

const privateGiftStatusLabels: Record<OwnPrivateGiftView['status'] | 'expired', string> = {
  pending: '等待回应',
  expired: '已过期限',
  accepted: '已接受并交付',
  declined: '已拒绝',
  withdrawn: '已撤回',
}

export function PrivateGiftsPanel({ gifts: rawGifts, entities, playerId, currentTick, projectionAvailable, loading, viewError, canPrepareAction, onPrepareAction }: {
  gifts: unknown
  entities: Record<string, CharacterEntity>
  playerId?: string
  currentTick: string | number
  projectionAvailable: boolean
  loading: boolean
  viewError: string | null
  canPrepareAction: boolean
  onPrepareAction: (text: string, action?: SceneRecordAction) => void
}) {
  const dataAvailable = Array.isArray(rawGifts)
  const gifts = dataAvailable ? rawGifts.filter(isOwnPrivateGift) : []
  const invalidCount = dataAvailable ? rawGifts.length - gifts.length : 0
  const currentTickValue = parsePrivateGiftTick(currentTick)
  const pendingCount = gifts.filter((gift) => gift.status === 'pending'
    && !(currentTickValue !== null && parsePrivateGiftTick(gift.expires_at_tick) !== null
      && currentTickValue >= parsePrivateGiftTick(gift.expires_at_tick)!)).length

  return <details className="shipment-panel promise-panel" aria-label="我的私人赠与">
    <summary className="shipment-panel-summary">
      <span><Icon name="box" size={14} />私人赠与</span>
      <small>{loading ? '读取中' : !projectionAvailable ? '角色投影未载入' : !dataAvailable ? '赠与投影未提供' : `${gifts.length} 条记录 · ${pendingCount} 条待回应`}</small>
    </summary>
    {loading && <p className="shipment-empty" role="status">正在读取私人赠与记录…</p>}
    {!loading && viewError && <p className="shipment-empty" role="status">无法读取当前分支的私人赠与记录。</p>}
    {!loading && !viewError && !projectionAvailable && <p className="shipment-empty">当前角色的世界投影尚未载入。</p>}
    {!loading && !viewError && projectionAvailable && !dataAvailable && <p className="shipment-empty">当前投影未提供私人赠与记录。</p>}
    {!loading && !viewError && projectionAvailable && dataAvailable && gifts.length === 0 && <p className="shipment-empty">目前没有与你相关的私人赠与。</p>}
    {!loading && !viewError && projectionAvailable && dataAvailable && gifts.length > 0 && <div className="shipment-list" aria-live="polite">
      {invalidCount > 0 && <p className="shipment-empty" role="alert">有 {invalidCount} 条赠与记录无法读取，已隐藏。</p>}
      {gifts.map((gift) => {
        const isGiver = gift.giver_id === playerId
        const counterpartId = isGiver ? gift.recipient_id : gift.giver_id
        const counterpartName = entities[counterpartId]?.name?.trim() || '对方（角色资料未载入）'
        const status = gift.status === 'pending' && currentTickValue !== null
          && (parsePrivateGiftTick(gift.expires_at_tick) ?? BigInt(-1)) <= currentTickValue
          ? 'expired'
          : gift.status
        const revision = exactRevisionText(gift.revision)
        const actionAllowed = canPrepareAction && Boolean(gift.gift_id) && revision !== null
        return <article className="shipment-card promise-card" key={gift.gift_id}>
          <header className="shipment-card-heading">
            <span className={`shipment-status ${status === 'declined' || status === 'withdrawn' || status === 'expired' ? 'shipment-status-spoiled' : ''}`}>{privateGiftStatusLabels[status]}</span>
            <small>{isGiver ? '你提出的赠与' : '向你提出的赠与'}</small>
          </header>
          <dl className="shipment-parties">
            <div><dt>送礼人</dt><dd>{isGiver ? '你' : counterpartName}</dd></div>
            <div><dt>收礼人</dt><dd>{isGiver ? counterpartName : '你'}</dd></div>
            <div><dt>礼物</dt><dd>{gift.resource_id} · {gift.quantity}</dd></div>
            <div><dt>提出 tick</dt><dd>{formatPrivateGiftTick(gift.offered_tick)}</dd></div>
            <div><dt>回应期限</dt><dd>{formatPrivateGiftTick(gift.expires_at_tick)}</dd></div>
            {gift.resolved_tick !== null && <div><dt>回应 tick</dt><dd>{formatPrivateGiftTick(gift.resolved_tick)}</dd></div>}
          </dl>
          <p className="occupation-id">赠与记录 · {gift.gift_id}</p>
          {gift.can_accept && status === 'pending' && <div className="promise-actions">
            <button type="button" className="button button-secondary button-small" onClick={() => onPrepareAction(`接受与 ${counterpartName} 的私人赠与`, { kind: 'resolve_private_gift', gift_id: gift.gift_id, expected_revision: revision!, operation: 'accept' })} disabled={!actionAllowed} aria-label={`预览接受 ${counterpartName} 提出的私人赠与`} title={canPrepareAction ? '核对赠与版本与物资后预览' : '清空待处理草稿或等待当前请求完成后再操作'}>准备接受</button>
          </div>}
          {gift.can_decline && status === 'pending' && <div className="promise-actions">
            <button type="button" className="button button-secondary button-small" onClick={() => onPrepareAction(`拒绝与 ${counterpartName} 的私人赠与`, { kind: 'resolve_private_gift', gift_id: gift.gift_id, expected_revision: revision!, operation: 'decline' })} disabled={!actionAllowed} aria-label={`预览拒绝 ${counterpartName} 提出的私人赠与`} title={canPrepareAction ? '核对赠与版本后预览' : '清空待处理草稿或等待当前请求完成后再操作'}>准备拒绝</button>
          </div>}
          {gift.can_withdraw && status === 'pending' && <div className="promise-actions">
            <button type="button" className="button button-secondary button-small" onClick={() => onPrepareAction(`撤回与 ${counterpartName} 的私人赠与`, { kind: 'resolve_private_gift', gift_id: gift.gift_id, expected_revision: revision!, operation: 'withdraw' })} disabled={!actionAllowed} aria-label={`预览撤回给 ${counterpartName} 的私人赠与`} title={canPrepareAction ? '核对赠与版本后预览' : '清空待处理草稿或等待当前请求完成后再操作'}>准备撤回</button>
          </div>}
          {gift.can_request_reply && status === 'pending' && <div className="promise-actions">
            <button type="button" className="button button-secondary button-small" onClick={() => onPrepareAction('请求收礼人自行决定是否回应私人赠与', { kind: 'request_private_gift_reply', gift_id: gift.gift_id, expected_revision: revision! })} disabled={!actionAllowed} aria-label={`预览请求 ${counterpartName} 自行回应私人赠与`} title={canPrepareAction ? '预览请求；收礼人自行决定' : '清空待处理草稿或等待当前请求完成后再操作'}>请求对方自行回应</button>
          </div>}
        </article>
      })}
    </div>}
    {!loading && !viewError && projectionAvailable && dataAvailable && gifts.length > 0 && <p className="shipment-empty">按钮会生成包含当前版本的结构化预览；由你确认后才处理。</p>}
  </details>
}

function isOwnPrivateGift(value: unknown): value is OwnPrivateGiftView {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const gift = value as Partial<OwnPrivateGiftView>
  return typeof gift.gift_id === 'string' && gift.gift_id.trim().length > 0
    && typeof gift.giver_id === 'string' && gift.giver_id.trim().length > 0
    && typeof gift.recipient_id === 'string' && gift.recipient_id.trim().length > 0
    && typeof gift.place_id === 'string' && gift.place_id.trim().length > 0
    && typeof gift.resource_id === 'string' && gift.resource_id.trim().length > 0
    && typeof gift.quantity === 'string' && isPositiveDecimalText(gift.quantity)
    && parsePrivateGiftTick(gift.offered_tick) !== null
    && parsePrivateGiftTick(gift.expires_at_tick) !== null
    && (typeof gift.revision === 'number' || typeof gift.revision === 'string') && exactRevisionText(gift.revision) !== null
    && (gift.status === 'pending' || gift.status === 'accepted' || gift.status === 'declined' || gift.status === 'withdrawn')
    && (gift.resolved_tick === null || parsePrivateGiftTick(gift.resolved_tick) !== null)
    && typeof gift.can_accept === 'boolean' && typeof gift.can_decline === 'boolean'
    && typeof gift.can_withdraw === 'boolean' && typeof gift.can_request_reply === 'boolean'
}

function parsePrivateGiftTick(value: unknown): bigint | null {
  if (typeof value === 'number') {
    if (!Number.isSafeInteger(value)) return null
    return BigInt(value)
  }
  if (typeof value !== 'string' || !/^-?(?:0|[1-9]\d*)$/.test(value)) return null
  try {
    const parsed = BigInt(value)
    return parsed >= -(2n ** 63n) && parsed <= (2n ** 63n) - 1n ? parsed : null
  } catch {
    return null
  }
}

function formatPrivateGiftTick(value: string | number): string {
  const parsed = parsePrivateGiftTick(value)
  return parsed === null ? '无法精确读取' : parsed.toString()
}

function isPositiveDecimalText(value: string): boolean {
  return /^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(value) && /[1-9]/.test(value)
}
