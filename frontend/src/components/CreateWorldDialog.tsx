import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { api, type Pack, type Settings } from '../api/client'
import { Icon } from './Icon'
import { useModalKeyboard } from './useModalKeyboard'

export type CreateWorldDraft = {
  pack_id: string
  pack_version?: string
  title: string
  player_name: string
  seed?: number
  population_mode: 'natural' | 'sustained'
  npc_autonomy_mode: 'off' | 'limited_v1' | 'diverse_v1'
  enable_living_world_v2?: true
}

function packVersionLabel(version: string, recommended: string) {
  return version === recommended ? `推荐版本 · v${version}` : `v${version}`
}

function recommendedVersion(pack: Pack, populationMode: 'natural' | 'sustained') {
  const versions = packVersions(pack, populationMode)
  if (pack.recommended_version && versions.includes(pack.recommended_version)) return pack.recommended_version
  const comparable = versions.filter((version) => /^\d+(?:\.\d+){1,3}$/.test(version))
    .sort((left, right) => compareVersions(left, right))
  return comparable.at(-1) ?? pack.version
}

function compareVersions(left: string, right: string) {
  const a = left.split('.').map(Number)
  const b = right.split('.').map(Number)
  for (let index = 0; index < Math.max(a.length, b.length); index += 1) {
    const difference = (a[index] ?? 0) - (b[index] ?? 0)
    if (difference) return difference
  }
  return 0
}

function packVersions(pack: Pack, populationMode: 'natural' | 'sustained') {
  const advertisedVersions = Array.isArray(pack.available_versions) ? pack.available_versions : []
  const sustainedVersions = populationMode === 'sustained' && Array.isArray(pack.sustained_available_versions)
    ? pack.sustained_available_versions
    : []
  return [...new Set([...advertisedVersions, ...sustainedVersions, pack.version]
    .filter((version): version is string => typeof version === 'string' && version.trim().length > 0))]
}

export function CreateWorldDialog({ packs, initialPackId, packStatus, onRetryPacks, onClose, onSubmit }: {
  packs: Pack[]
  initialPackId?: string
  packStatus: 'loading' | 'ready' | 'failed'
  onRetryPacks: () => void
  onClose: () => void
  onSubmit: (draft: CreateWorldDraft, idempotencyKey: string) => Promise<void>
}) {
  const initialPack = packs.find(pack => pack.pack_id === initialPackId) ?? packs[0]
  const [packId, setPackId] = useState(initialPack?.pack_id ?? '')
  const [packVersion, setPackVersion] = useState(initialPack ? recommendedVersion(initialPack, 'natural') : '')
  const [title, setTitle] = useState('')
  const [playerName, setPlayerName] = useState('')
  const [seed, setSeed] = useState('')
  const [populationMode, setPopulationMode] = useState<'natural' | 'sustained'>('natural')
  const [npcAutonomyMode, setNpcAutonomyMode] = useState<'off' | 'limited_v1' | 'diverse_v1'>('off')
  const [livingWorldV2Enabled, setLivingWorldV2Enabled] = useState(false)
  const [runtimeSettings, setRuntimeSettings] = useState<Settings | null>(null)
  const [runtimeSettingsError, setRuntimeSettingsError] = useState('')
  const [runtimeSettingsAttempt, setRuntimeSettingsAttempt] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const key = useRef(crypto.randomUUID())
  const dialogRef = useRef<HTMLElement>(null)
  useModalKeyboard(dialogRef, { onClose, busy: submitting })
  const updateDraft = (update: () => void) => { key.current = crypto.randomUUID(); update() }
  useEffect(() => {
    let active = true
    void api.getSettings().then((settings) => { if (active) { setRuntimeSettings(settings); setRuntimeSettingsError('') } })
      .catch((reason) => { if (active) setRuntimeSettingsError(reason instanceof Error ? reason.message : '运行设置暂时无法读取。') })
    return () => { active = false }
  }, [runtimeSettingsAttempt])
  const selectedPack = packs.find((pack) => pack.pack_id === packId) ?? packs[0]
  const availableVersions = selectedPack ? packVersions(selectedPack, populationMode) : []
  const recommended = selectedPack ? recommendedVersion(selectedPack, populationMode) : ''
  const selectedVersion = selectedPack && availableVersions.includes(packVersion) ? packVersion : recommended
  const selectedSimulation = selectedPack?.simulation_profiles?.[selectedVersion]
  const networkAvailable = runtimeSettings?.cloud_allowed === true && runtimeSettings.local_only !== true
  const strictBudget = runtimeSettings?.budget?.mode === 'strict' ? runtimeSettings.budget : null
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (submitting || packStatus !== 'ready' || !selectedPack || !title.trim() || !playerName.trim()) return
    const parsedSeed = seed.trim() === '' ? undefined : Number(seed)
    if (seed.trim() !== '' && (!/^-?\d+$/.test(seed.trim()) || !Number.isSafeInteger(parsedSeed))) {
      setError('随机种子必须是安全整数；留空则由引擎按默认方式生成。')
      return
    }
    setSubmitting(true); setError('')
    try {
      await onSubmit({
        pack_id: selectedPack.pack_id,
        ...(selectedVersion ? { pack_version: selectedVersion } : {}),
        title: title.trim(),
        player_name: playerName.trim(),
        ...(parsedSeed === undefined ? {} : { seed: parsedSeed }),
        population_mode: populationMode,
        npc_autonomy_mode: npcAutonomyMode,
        ...(livingWorldV2Enabled ? { enable_living_world_v2: true as const } : {}),
      }, key.current)
    }
    catch (reason) { setError(reason instanceof Error ? reason.message : '创建请求失败，请重试。') }
    finally { setSubmitting(false) }
  }

  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !submitting) onClose() }}>
      <section ref={dialogRef} tabIndex={-1} className="create-dialog" role="dialog" aria-modal="true" aria-labelledby="create-title">
        <div className="dialog-topline"><span className="eyebrow"><span className="eyebrow-line" />新建存档</span><button type="button" className="icon-button" onClick={onClose} aria-label="关闭" disabled={submitting}><Icon name="close" /></button></div>
        <div className="dialog-heading"><div className="dialog-glyph"><Icon name="orbit" size={23} /></div><h2 id="create-title">让一个世界开始。</h2><p>选择一份已发布的设定包，再为你的存档与角色命名。</p></div>
        {packStatus === 'loading' ? <p className="pack-empty" role="status">正在读取设定包。</p>
          : packStatus === 'failed' ? <div className="pack-empty" role="status"><strong>暂时无法读取设定包</strong><button type="button" className="button button-secondary" onClick={onRetryPacks}>重试设定包</button></div>
          : !selectedPack ? <div className="pack-empty"><div className="pack-empty-icon"><Icon name="archive" size={20} /></div><strong>当前没有可用的设定包</strong><span>后台尚未发布创建模板。</span></div> : <form onSubmit={(event) => void submit(event)}>
          <label className="field-label" htmlFor="pack-choice">世界设定包</label><select id="pack-choice" value={selectedPack.pack_id} onChange={(event) => updateDraft(() => {
            const nextPackId = event.target.value
            setPackId(nextPackId)
            setPackVersion(packs.find((pack) => pack.pack_id === nextPackId) ? recommendedVersion(packs.find((pack) => pack.pack_id === nextPackId)!, populationMode) : '')
          })}>{packs.map((pack) => <option key={pack.pack_id} value={pack.pack_id}>{pack.title} · v{pack.version}</option>)}</select>
          {selectedPack && <div className="pack-description" aria-live="polite">
            {selectedPack.subtitle && <strong>{selectedPack.subtitle}</strong>}
            {(selectedPack.summary || selectedPack.description) && <p>{selectedPack.summary || selectedPack.description}</p>}
          </div>}
          {selectedPack?.opening_choices?.length ? <fieldset className="pack-opening-choices">
            <legend>开局玩法</legend>
            {selectedPack.opening_choices.map(({ title, description, version }) => version ? (
              <button type="button" key={title} aria-pressed={version === selectedVersion}
                disabled={submitting || !availableVersions.includes(version)}
                onClick={() => updateDraft(() => setPackVersion(version))}>
                <strong>{title}</strong><span>{description}</span>
              </button>
            ) : <p key={title}><strong>{title}</strong> {description}</p>)}
          </fieldset> : null}
          <label className="field-label" htmlFor="world-title">世界名称</label><input id="world-title" data-dialog-initial-focus value={title} onChange={(event) => updateDraft(() => setTitle(event.target.value))} placeholder="例如：雾港之后" maxLength={80} required />
          <label className="field-label" htmlFor="player-name">你的角色名</label><input id="player-name" value={playerName} onChange={(event) => updateDraft(() => setPlayerName(event.target.value))} placeholder="角色在世界里的名字" maxLength={60} required />
          <label className="living-world-v2-toggle" htmlFor="living-world-v2-create">
            <span>启用 Living World v2</span>
            <input id="living-world-v2-create" type="checkbox" checked={livingWorldV2Enabled} disabled={submitting}
              onChange={(event) => updateDraft(() => setLivingWorldV2Enabled(event.target.checked))} />
          </label>
          <p className="living-world-v2-help">默认关闭。启用后，本新世界会加入 Living World v2 的人物日程与地区长期演化策略。世界创建本身不会调用模型；只有在达到获准决策节点并且配置了相应路由时才可能发生调用。</p>
          <section className="effective-mode-summary" aria-labelledby="effective-mode-title">
            <h3 id="effective-mode-title">此开局实际会运行</h3>
            <p><strong>{selectedPack ? packVersionLabel(selectedVersion, recommended) : '尚未选择设定包'}</strong></p>
            {selectedSimulation ? <ul>
              <li>{selectedSimulation.standing_reviews === true ? '包含角色目标定期复审' : selectedSimulation.standing_reviews === false ? '不登记角色目标定期复审' : '角色目标复审状态未提供'}</li>
              <li>{selectedSimulation.ambient === true ? '包含地区环境事件候选' : selectedSimulation.ambient === false ? '不登记地区环境事件策略' : '地区环境策略状态未提供'}</li>
              <li>{selectedSimulation.organization_reviews === true ? '包含机构目标复审' : selectedSimulation.organization_reviews === false ? '不登记机构复审策略' : '机构复审状态未提供'}</li>
            </ul> : <p>当前设定包尚未返回此版本的模拟机制清单；不根据版本名称推断具体排程。</p>}
            <p>{npcAutonomyMode === 'off' ? '额外 NPC 自治：关闭。' : npcAutonomyMode === 'limited_v1' ? '额外 NPC 自治：少量角色复审。' : '额外 NPC 自治：旅行与储备复审。'}{livingWorldV2Enabled ? ' Living World v2 已启用。' : ' Living World v2 已关闭。'}</p>
            <p>{runtimeSettings ? runtimeSettings.cloud_allowed === undefined ? '联网模型：服务未报告独立授权状态，暂无法判断远端发送是否获准。' : networkAvailable ? `联网模型：已授权；${strictBudget ? `严格费用上限为 ${strictBudget.amount} ${strictBudget.currency}` : '未设置严格费用上限'}。` : '联网模型：当前未授权或被本地限定；可继续使用本地路由。' : runtimeSettingsError ? `无法读取联网授权和费用上限：${runtimeSettingsError}` : '正在读取联网授权和费用上限…'}</p>
            {runtimeSettingsError && <button type="button" className="text-button" onClick={() => setRuntimeSettingsAttempt((attempt) => attempt + 1)}>重试运行设置读取</button>}
          </section>
          <details className="world-creation-options">
            <summary>{selectedPack && selectedVersion !== recommended ? '高级设定 · 历史开局' : '高级设定 · 人口、自治与种子'}</summary>
            {selectedPack && availableVersions.length > 1 && <>
              <label className="field-label" htmlFor="pack-version">设定包版本</label>
              <select id="pack-version" value={selectedVersion} aria-describedby="pack-version-help" onChange={(event) => updateDraft(() => setPackVersion(event.target.value))}>
                {availableVersions.map((version) => <option key={version} value={version}>
                  {packVersionLabel(version, recommended)}
                </option>)}
              </select>
              <div className="pack-description" id="pack-version-help">
                {selectedSimulation ? '模拟机制清单见上方。' : '采用所选设定包版本；服务尚未提供额外版本说明。'}
              </div>
            </>}
            <label className="field-label" htmlFor="population-mode">人口补充方式</label>
            <select id="population-mode" value={populationMode} aria-describedby="population-mode-help" onChange={(event) => updateDraft(() => {
              const nextMode = event.target.value as 'natural' | 'sustained'
              const nextAvailableVersions = selectedPack ? packVersions(selectedPack, nextMode) : []
              if (selectedPack && !nextAvailableVersions.includes(packVersion)) setPackVersion(recommendedVersion(selectedPack, nextMode))
              setPopulationMode(nextMode)
            })}>
              <option value="natural">自然演化</option>
              <option value="sustained">有限补充</option>
            </select>
            <div className="pack-description" id="population-mode-help">自然模式不设置固定席位回补。有限补充会按地区配额和总量上限回补具名角色。</div>
            <label className="field-label" htmlFor="npc-autonomy-mode">额外 NPC 自治</label>
            <select id="npc-autonomy-mode" value={npcAutonomyMode} aria-describedby="npc-autonomy-mode-help" onChange={(event) => updateDraft(() => setNpcAutonomyMode(event.target.value as 'off' | 'limited_v1' | 'diverse_v1'))}>
              <option value="off">关闭</option>
              <option value="limited_v1">有限自主（旧版 v1）</option>
              <option value="diverse_v1">旅行与采购</option>
            </select>
            <div className="pack-description" id="npc-autonomy-mode-help">
              {npcAutonomyMode === 'off'
                ? '默认关闭额外复审。设定包自带的日程和复审仍按上方清单运行。'
                : npcAutonomyMode === 'limited_v1'
                  ? '旧版有限自主：为少量具名 NPC 安排复审。到达节点时调用已配置的规划模型。服务不可用时记录暂缓，世界可以继续推进。'
                  : '为 1 位关键 NPC 和 2 位居民安排首轮复审，分别检查旅行和储备。到达节点时才调用规划模型，由他们依据当前条件决定。服务不可用时暂缓。'}
            </div>
            <label className="field-label" htmlFor="world-seed">随机种子 <span className="field-optional">可选</span></label>
            <input id="world-seed" type="number" inputMode="numeric" step="1" value={seed} onChange={(event) => updateDraft(() => setSeed(event.target.value))} placeholder="留空使用默认生成" aria-describedby="world-seed-help" />
            <div className="pack-description" id="world-seed-help">相同设定包、世界名、角色名和种子会生成相同的初始世界。支持正负安全整数。</div>
          </details>
          {error && <p className="form-error" role="alert">{error}</p>}
          <button type="submit" className="button button-primary dialog-submit" disabled={submitting}>{submitting ? <><Icon name="spinner" size={16} />提交中…</> : <>创建世界 <Icon name="arrow-right" size={16} /></>}</button>
        </form>}
        <div className="dialog-foot"><Icon name="lock" size={13} />创建任务由本地引擎处理；离开页面不会让未提交的世界生效。</div>
      </section>
    </div>
  )
}
