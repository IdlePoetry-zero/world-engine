import { useEffect, useRef, useState } from 'react'
import { ApiError, api, type WorldConstraint, type WorldConstraintHardGuard, type WorldConstraintScope, type WorldConstraintsSnapshot } from '../api/client'
import { Icon } from './Icon'

const hardGuards: { id: WorldConstraintHardGuard; label: string }[] = [
  { id: 'no_death', label: '禁止死亡' },
  { id: 'no_romance', label: '禁止恋爱关系' },
  { id: 'no_departure', label: '禁止离开' },
]
const scopeLabels: Record<WorldConstraintScope, string> = { global: '全局', tier: '人物档位', entity: '指定人物' }
const tierLabels: Record<NonNullable<WorldConstraint['target_tier']>, string> = { core: '核心', supporting: '重要配角', background: '背景人物' }

type LoadState =
  | { key: string; status: 'loading' }
  | { key: string; status: 'ready'; snapshot: WorldConstraintsSnapshot }
  | { key: string; status: 'failed'; message: string }
  | { key: string; status: 'unauthorized' }

export function WorldConstraintsPanel({ worldId, branchId, onUpdated }: { worldId: string; branchId: string; onUpdated: () => void }) {
  const scopeKey = `${worldId}:${branchId}`
  const requestEpoch = useRef(0)
  const [load, setLoad] = useState<LoadState | null>(null)
  const [rules, setRules] = useState<WorldConstraint[]>([])
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    const epoch = ++requestEpoch.current
    let active = true
    void api.worldConstraints(worldId, branchId).then((snapshot) => {
      if (!active || requestEpoch.current !== epoch) return
      setRules(snapshot.rules.map((rule) => ({ ...rule, hard_guards: [...rule.hard_guards] })))
      setLoad({ key: scopeKey, status: 'ready', snapshot })
    }).catch((reason: unknown) => {
      if (!active || requestEpoch.current !== epoch) return
      if (reason instanceof ApiError && reason.status === 403) {
        setLoad({ key: scopeKey, status: 'unauthorized' })
      } else {
        setLoad({ key: scopeKey, status: 'failed', message: reason instanceof Error ? reason.message : '无法读取世界铁律。' })
      }
    })
    return () => { active = false; if (requestEpoch.current === epoch) requestEpoch.current += 1 }
  }, [worldId, branchId, scopeKey])

  const visibleLoad = load?.key === scopeKey ? load : null
  if (!visibleLoad || visibleLoad.status === 'loading' || visibleLoad.status === 'unauthorized') return null
  if (visibleLoad.status === 'failed') return <div className="constraint-load-error" role="status">{visibleLoad.message || '世界铁律暂时无法读取。'}<button type="button" className="text-button" onClick={() => {
    setLoad({ key: scopeKey, status: 'loading' })
    const epoch = ++requestEpoch.current
    void api.worldConstraints(worldId, branchId).then((snapshot) => {
      if (requestEpoch.current !== epoch) return
      setRules(snapshot.rules.map((rule) => ({ ...rule, hard_guards: [...rule.hard_guards] })))
      setLoad({ key: scopeKey, status: 'ready', snapshot })
    }).catch((reason: unknown) => {
      if (requestEpoch.current !== epoch) return
      setLoad(reason instanceof ApiError && reason.status === 403
        ? { key: scopeKey, status: 'unauthorized' }
        : { key: scopeKey, status: 'failed', message: reason instanceof Error ? reason.message : '无法读取世界铁律。' })
    })
  }}>重试</button></div>

  const addRule = () => {
    if (rules.length >= 128) return
    setSaveError(null)
    setRules((current) => [...current, {
      constraint_id: crypto.randomUUID(), text: '', scope: 'global', target_entity_id: null,
      target_tier: null, hard_guards: [], active: true,
    }])
  }
  const updateRule = (constraintId: string, update: Partial<WorldConstraint>) => {
    setSaveError(null)
    setRules((current) => current.map((rule) => rule.constraint_id === constraintId ? { ...rule, ...update } : rule))
  }
  const save = async () => {
    if (saving || visibleLoad.status !== 'ready') return
    const cleaned = rules.map((rule) => ({ ...rule, text: rule.text.trim() }))
    if (cleaned.some((rule) => rule.text.length < 1 || rule.text.length > 240)) {
      setSaveError('每条规则都需要 1 至 240 个字符。')
      return
    }
    if (cleaned.some((rule) => (rule.scope === 'entity' && !rule.target_entity_id) || (rule.scope === 'tier' && !rule.target_tier))) {
      setSaveError('请为人物档位或指定人物规则选择目标。')
      return
    }
    setSaving(true)
    setSaveError(null)
    setNotice(null)
    const epoch = requestEpoch.current
    try {
      // Ordinary turns advance the branch even when nobody edits its rules.
      // Rebase only when the rule set is unchanged. PUT still checks the version.
      const latest = await api.worldConstraints(worldId, branchId)
      if (requestEpoch.current !== epoch) return
      if (JSON.stringify(latest.rules) !== JSON.stringify(visibleLoad.snapshot.rules)) {
        setSaveError('此分支的铁律已被其他操作修改。请先复制草稿，再刷新页面核对。')
        return
      }
      const snapshot = await api.updateWorldConstraints(worldId, branchId, {
        expected_version: latest.state_version,
        command_id: crypto.randomUUID(),
        rules: cleaned,
      })
      if (requestEpoch.current !== epoch) return
      setRules(snapshot.rules.map((rule) => ({ ...rule, hard_guards: [...rule.hard_guards] })))
      setLoad({ key: scopeKey, status: 'ready', snapshot })
      setNotice('世界铁律已保存。')
      onUpdated()
    } catch (reason) {
      if (requestEpoch.current !== epoch) return
      setSaveError(reason instanceof Error ? reason.message : '保存失败，草稿仍保留。')
    } finally {
      if (requestEpoch.current === epoch) setSaving(false)
    }
  }

  return <details className="world-constraints-panel">
    <summary><span className="constraints-icon"><Icon name="shield" size={15} /></span><strong>世界铁律</strong><small>{rules.length} 条</small><Icon className="constraints-chevron" name="chevron" size={14} /></summary>
    <div className="constraints-content">
      <p className="constraints-intro">约束会参与之后的规则裁定；调整会记录在当前分支历史中。</p>
      {rules.length === 0 && <p className="constraints-empty">当前分支尚未登记世界铁律。</p>}
      <div className="constraints-list">
        {rules.map((rule, index) => <fieldset disabled={saving} className="constraint-rule" key={rule.constraint_id}>
          <legend>规则 {index + 1}</legend>
          <label className="constraint-active"><input type="checkbox" checked={rule.active} onChange={(event) => updateRule(rule.constraint_id, { active: event.target.checked })} />启用</label>
          <label className="constraint-field constraint-text"><span>规则内容</span><textarea value={rule.text} maxLength={240} rows={2} onChange={(event) => updateRule(rule.constraint_id, { text: event.target.value })} aria-label={`规则 ${index + 1} 内容`} /><small>{rule.text.length}/240</small></label>
          <label className="constraint-field"><span>适用范围</span><select value={rule.scope} onChange={(event) => {
            const scope = event.target.value as WorldConstraintScope
            updateRule(rule.constraint_id, { scope, target_entity_id: scope === 'entity' ? rule.target_entity_id : null, target_tier: scope === 'tier' ? rule.target_tier : null })
          }}>{Object.entries(scopeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          {rule.scope === 'entity' && <label className="constraint-field"><span>指定人物</span><select value={rule.target_entity_id ?? ''} onChange={(event) => updateRule(rule.constraint_id, { target_entity_id: event.target.value || null })}><option value="">选择人物</option>{visibleLoad.snapshot.targets.map((target) => <option key={target.id} value={target.id}>{target.name}</option>)}</select></label>}
          {rule.scope === 'tier' && <label className="constraint-field"><span>人物档位</span><select value={rule.target_tier ?? ''} onChange={(event) => updateRule(rule.constraint_id, { target_tier: (event.target.value || null) as WorldConstraint['target_tier'] })}><option value="">选择档位</option>{Object.entries(tierLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>}
          <div className="constraint-guards" role="group" aria-label={`规则 ${index + 1} 硬性护栏`}>
            <span>硬性护栏</span>{hardGuards.map(({ id, label }) => <label key={id}><input type="checkbox" checked={rule.hard_guards.includes(id)} onChange={(event) => updateRule(rule.constraint_id, { hard_guards: event.target.checked ? [...rule.hard_guards, id] : rule.hard_guards.filter((guard) => guard !== id) })} />{label}</label>)}
          </div>
          <button type="button" className="constraint-remove" onClick={() => setRules((current) => current.filter((item) => item.constraint_id !== rule.constraint_id))} aria-label={`删除规则 ${index + 1}`}>删除</button>
        </fieldset>)}
      </div>
      <div className="constraints-actions"><button type="button" className="button button-secondary button-small" onClick={addRule} disabled={rules.length >= 128 || saving}>添加规则</button><button type="button" className="button button-primary button-small" onClick={() => void save()} disabled={saving}>{saving ? '正在保存…' : '保存铁律'}</button></div>
      {rules.length >= 128 && <small className="constraints-limit">最多 128 条规则。</small>}
      {saveError && <p className="constraints-error" role="alert">{saveError}</p>}{notice && <p className="constraints-notice" role="status">{notice}</p>}
    </div>
  </details>
}
