import type { CharacterEntity, OwnShipment } from '../api/client'
import { Icon } from './Icon'
export function ShipmentsPanel({ shipments, entities, playerName, projectionAvailable, loading, viewError, canPrepareAction, onReceive }: {
  shipments: OwnShipment[]
  entities: Record<string, CharacterEntity>
  playerName: string
  projectionAvailable: boolean
  loading: boolean
  viewError: string | null
  canPrepareAction: boolean
  onReceive: (shipmentId: string) => void
}) {
  return <details className="shipment-panel" aria-label="角色货运状态">
    <summary className="shipment-panel-summary">
      <span><Icon name="box" size={14} />货运状态</span>
      <small>{shipments.length ? `关联运单 ${shipments.length} 笔` : '展开查看运单'}</small>
    </summary>
    {loading && <p className="shipment-empty" role="status">正在读取货运投影…</p>}
    {!loading && viewError && <p className="shipment-empty" role="status">无法读取当前分支的货运状态。</p>}
    {!loading && !viewError && !projectionAvailable && <p className="shipment-empty">当前角色的世界投影尚未载入。</p>}
    {!loading && !viewError && projectionAvailable && shipments.length === 0 && <p className="shipment-empty">目前没有与你的角色关联的运单。</p>}
    {!loading && !viewError && projectionAvailable && shipments.length > 0 && <div className="shipment-list" aria-live="polite">
      {shipments.map((shipment) => {
        const spoiled = shipment.status === 'spoiled' || shipment.spoiled === true
        const senderName = shipment.role === 'sender'
          ? playerName
          : shipment.sender_id ? entities[shipment.sender_id]?.name ?? '发货方' : '发货方（身份未提供）'
        const origin = shipment.origin_place_name || entities[shipment.origin_place_id]?.name || '未显示地点'
        const destinationName = shipment.destination_place_name || entities[shipment.destination_place_id]?.name
        const destination = destinationName ?? '未显示地点'
        const receiverName = shipment.role === 'receiver'
          ? playerName
          : shipment.receiving_custody === 'place_depot' ? `${destinationName ?? '目的地'}仓点`
            : shipment.receiver_id ? entities[shipment.receiver_id]?.name ?? '收货方' : '收货方（身份未提供）'
        const canReceive = shipment.can_receive && shipment.role === 'receiver'
        const arrived = shipment.arrived_tick !== undefined && shipment.arrived_tick !== null
        return <article className="shipment-card" key={shipment.shipment_id}>
          <header className="shipment-card-heading">
            <span className={`shipment-status ${spoiled ? 'shipment-status-spoiled' : ''}`}>{shipmentStatusLabel(shipment.status, spoiled)}</span>
            <small>{shipment.role === 'sender' ? '你的角色：发货方' : shipment.role === 'receiver' ? '你的角色：收货方' : '货运参与方'}</small>
          </header>
          <p className="shipment-route" aria-label={`路线：${origin} 至 ${destination}`}>
            <span>{origin}</span><span aria-hidden="true">→</span><span>{destination}</span>
          </p>
          <dl className="shipment-parties">
            <div><dt>发货方</dt><dd>{senderName}</dd></div>
            <div><dt>收货方</dt><dd>{receiverName}</dd></div>
          </dl>
          <div className="shipment-cargo" aria-label="货物清单">
            {shipment.cargo.map((line) => <div className="shipment-cargo-row" key={line.resource_id}>
              <span>{line.resource_id}</span>
              <strong>{line.remaining_quantity !== undefined && line.remaining_quantity !== null
                ? `${String(line.remaining_quantity)} / ${String(line.quantity)}`
                : spoiled ? `原始 ${String(line.quantity)} · 余量未提供` : String(line.quantity)}</strong>
              {line.spoiled_quantity !== undefined && line.spoiled_quantity !== null && <small>变质 {String(line.spoiled_quantity)}</small>}
              {line.delivered_quantity !== undefined && line.delivered_quantity !== null && <small>已交付 {String(line.delivered_quantity)}</small>}
            </div>)}
          </div>
          {shipment.remaining_quantity !== undefined && shipment.remaining_quantity !== null && <p className="shipment-remaining">剩余总量：{String(shipment.remaining_quantity)}</p>}
          <p className="shipment-arrival">{arrived ? `已抵达 · tick ${String(shipment.arrived_tick)}` : `预计抵达 · tick ${String(shipment.arrival_tick)}`}</p>
          {shipment.status === 'awaiting_receipt' && !canReceive && shipment.role === 'receiver' && <p className="shipment-receive-note">到达收货地点后即可领取。</p>}
          {canReceive && <button
            className="button button-secondary button-small shipment-receive-button"
            onClick={() => onReceive(shipment.shipment_id)}
            disabled={!canPrepareAction}
            aria-label={`预览接收运单 ${shipment.shipment_id.slice(0, 8)}`}
            title={canPrepareAction ? '核对运单后预览接收操作' : '清空待处理草稿或等待当前请求完成后再操作'}
          >准备领取</button>}
        </article>
      })}
    </div>}
  </details>
}

function shipmentStatusLabel(status: string, spoiled: boolean) {
  if (spoiled) return '货物已变质'
  return ({ in_transit: '运输中', awaiting_receipt: '等待收货', delivered: '已交付' } as Record<string, string>)[status] ?? `状态：${status}`
}
