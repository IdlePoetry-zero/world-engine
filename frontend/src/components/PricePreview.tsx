import { useEffect, useState } from 'react'
import { get } from '../api/transport'
import './PricePreview.css'

type Price = {
  provider: string; model: string; status: string; warnings: string[]
  cache_write?: string; max_cache_write?: string
  currency?: string; input?: string; cached?: string; output?: string
  source?: string; expires_at?: string; long_input_threshold?: number; max?: string[]
}
type Preview = {
  items: Price[]
  budget: { mode: string; remaining?: string; currency?: string; reserved?: string }
}

const labels: Record<string, string> = {
  expired: '价卡已到期，请更新价目', future: '当前没有生效的价卡', missing: '该连接或模型尚未收录',
  invalid: '价目文件无效或时段重叠', disabled: '连接已停用', currency: '预算与价格币种不一致',
  insufficient: '可用预算不足', unreconciled: '有待核销的请求', local_only: '云端发送已关闭',
  local: '本地连接，不占云端预算',
}

export function PricePreview({ revision = '' }: { revision?: string }) {
  const [result, setResult] = useState<{ revision: string; refresh: number; value: Preview | 'error' }>()
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    let live = true
    const setState = (value: Preview | 'error') => setResult({ revision, refresh, value })
    void get<Preview>('/operations/prices').then((value) => {
      if (live) setState(Array.isArray(value?.items) && value.budget ? value : 'error')
    }).catch(() => { if (live) setState('error') })
    return () => { live = false }
  }, [revision, refresh])
  const state = result?.revision === revision && result.refresh === refresh ? result.value : undefined
  if (!state) return <p className="price-note">正在读取本地价目…</p>
  const reload = <button type="button" className="button button-small button-secondary" onClick={() => setRefresh(x => x + 1)}>刷新价目</button>
  if (state === 'error') return <div className="price-note">暂时无法读取价目 {reload}</div>
  const { items, budget } = state
  if (!items.length) return <p className="price-note">尚未配置模型路由</p>
  const cloud = items.filter(x => x.status !== 'local')
  if (!cloud.length) return <p className="price-note">已选路由均使用本地连接</p>
  const warnings = [...new Set(cloud.flatMap(x => [x.status, ...x.warnings]).filter(x => labels[x]))]
  return <details className="price-note" open={warnings.length > 0}>
    <summary>模型费用 · {budget.mode === 'strict' ? '剩余 ' + budget.remaining + ' ' + budget.currency : '未设硬上限'}
      {warnings.length > 0 && <strong> · {warnings.map(x => labels[x]).join('，')}</strong>}
    </summary>
    <p>每百万文本词元的输入 / 缓存命中 / 输出单价。按实际请求逐次核对，整段费用随世界变化。{reload}</p>
    {items.map((item, index) => <div className="price-row" key={index}>
      <b>{item.provider} · {item.model || '未选择模型'}</b>
      {item.status === 'priced' ? <>
        <span>{item.input} / {item.cached ?? '未知'} / {item.output} {item.currency}</span>
        {item.max && <small>{item.long_input_threshold ? '输入超过 ' + item.long_input_threshold : '高峰预留'} · {item.max.join(' / ')}</small>}
        {item.cache_write && <small>缓存写入 {item.cache_write}{item.max_cache_write && ` · 长输入 ${item.max_cache_write}`}。缺少写入明细时按上限估算。</small>}
        <small>{item.source} {item.expires_at && ' · 有效至 ' + new Date(item.expires_at).toLocaleString()}</small>
      </> : <span>{labels[item.status]}</span>}
      {item.warnings.map(w => <strong key={w}>{labels[w]}</strong>)}
    </div>)}
  </details>
}
