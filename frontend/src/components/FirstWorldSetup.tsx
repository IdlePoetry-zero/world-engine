import { useEffect, useState } from 'react'
import { api, type ModelInfo, type Provider, type Settings } from '../api/client'
import { errorMessage } from '../utils'

export function FirstWorldSetup({ onCreate }: { onCreate: () => void }) {
  const [providers, setProviders] = useState<Provider[]>([])
  const [settings, setSettings] = useState<Settings>()
  const [id, setId] = useState('')
  const [model, setModel] = useState('')
  const [found, setFound] = useState<ModelInfo[]>([])
  const [consent, setConsent] = useState(false)
  const [secret, setSecret] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [credentialProvider, setCredentialProvider] = useState('')
  const credentialsAvailable = Boolean(id && credentialProvider === id)
  useEffect(() => {
    let active = true
    if (id) api.getProviderCredential(id).then(status => {
      if (active) setCredentialProvider(status.backend !== 'unavailable' ? id : '')
    }).catch(() => {})
    return () => { active = false }
  }, [id])
  const selected = providers.find(p => p.provider_id === id)
  const directoryBlocked = selected && !selected.is_local_endpoint && settings?.local_only
  useEffect(() => {
    let alive = true
    Promise.all([api.listProviders(), api.getSettings()]).then(([list, config]) => {
      if (!alive) return
      const enabled = list.items.filter(p=>p.enabled)
      const first = enabled.find(p=>p.is_local_endpoint && config.local_only) ?? enabled[0]
      setSettings(config); setProviders(enabled); setId(first?.provider_id ?? ''); setModel(first?.default_model ?? '')
    }).catch(error => { if (alive) setNotice(errorMessage(error)) })
    return () => { alive = false }
  }, [])
  function choose(next: string) {
    setId(next); setModel(providers.find(p=>p.provider_id===next)?.default_model ?? '')
    setSecret(''); setConsent(false); setFound([]); setNotice(''); setSaved(false)
  }
  async function inspect() {
    if (!selected) return
    setBusy(true)
    try {
      const result = await api.probeProvider(selected.provider_id)
      const models = result.models ?? []
      setFound(models)
      if (!models.some(m=>m.id===model)) setModel(models[0]?.id ?? '')
      setNotice(models.length ? `已发现 ${models.length} 个模型，尚未发送生成请求。` : '未发现已安装的模型。可在「模型与运行」检查服务地址。')
    } catch (e) { setNotice(errorMessage(e)) } finally {setBusy(false)}
  }
  async function save() {
    if (!selected || !settings || !model.trim() || (!selected.is_local_endpoint && !consent)) return
    setBusy(true)
    try {
      if (secret) { await api.saveProviderCredential(id, secret); setSecret('') }
      const routes = { ...settings.routes }
      const generationRoles = ['intent', 'gm_answer', 'npc_decision', 'npc_plan_review', 'social_adjudication', 'narration', 'memory_summary', 'author_assist']
      for (const role of generationRoles) {
        routes[role] = { ...routes[role], provider_id: id, model: model.trim(), fallbacks: [] }
      }
      const updated = await api.updateSettings({ ...settings, local_only: selected.is_local_endpoint, routes })
      setSettings(updated); setSaved(true); setNotice('对话与模拟职责已保存。可以开始建档。')
    } catch (e) {setNotice(errorMessage(e))} finally {setBusy(false)}
  }
  return <details className="world-creation-options"><summary>首次游玩 · 连接模型</summary>
    <fieldset disabled={busy}><label>服务<select value={id} onChange={e=>choose(e.target.value)}>{providers.map(p=><option key={p.provider_id} value={p.provider_id}>{p.name}</option>)}</select></label>
      {selected && !selected.is_local_endpoint && <>
        {credentialsAvailable ? <label>更新此服务的密钥（可选）<input type="password" autoComplete="off" value={secret} onChange={e=>setSecret(e.target.value)} /></label> : <p>系统密钥库暂不可用。已有凭据或受支持的环境变量仍可用于模型连接。</p>}
        <label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} />允许向 {selected.base_url} 发送请求。游玩中的生成可能计费。</label>
      </>}
      <button type="button" disabled={!selected || directoryBlocked || (!selected.is_local_endpoint && !consent)} onClick={()=>void inspect()}>检测服务与模型目录</button>
      {directoryBlocked && <p>当前只允许本地请求。可先填写云端模型名并保存授权，再检测其目录。</p>}
      <label>使用的模型<input list="first-world-models" value={model} onChange={e=>{setModel(e.target.value);setSaved(false)}} /></label>
      <datalist id="first-world-models">{found.map(m=><option key={m.id} value={m.id}/>)}</datalist>
      <p>生成职责共用所选模型，嵌入保留原路由。目录只确认模型名称；结构化输出由服务端在调用时校验。</p>
      <button type="button" disabled={!settings || !selected || !model.trim() || (!selected.is_local_endpoint && !consent)} onClick={()=>void save()}>应用到对话与模拟职责</button>
      {saved && <button type="button" onClick={onCreate}>选择世界并建档</button>}
    </fieldset>
    {notice && <p role="status">{notice}</p>}
  </details>
}
