import { useCallback, useEffect, useState } from 'react'
import { api, type Pack, type RecommendedWorldPack, type World, type WorldPackImportResult } from '../api/client'
import { InlineState } from '../components/States'
import { Icon } from '../components/Icon'
import { WorldPackImport } from '../components/WorldPackImport'
import { RecommendedWorldPackPanel } from '../components/RecommendedWorldPackPanel'
import { FirstWorldSetup } from '../components/FirstWorldSetup'
import { errorMessage, worldStatusLabel } from '../utils'
import { BackupPreview } from './HistoryPage'

export function LibraryPage({ worlds, lastPlayedBranchIds, packs, loading, error, onSelect, onCreate, onRetry, onRecommendedWorldCreated }: {
  worlds: World[]
  lastPlayedBranchIds: Record<string, string | null | undefined>
  packs: Pack[]
  loading: boolean
  error: Error | null
  onSelect: (id: string, branchId: string | null) => void
  onCreate: (packId?: string) => void
  onRetry: () => void
  onRecommendedWorldCreated: (world: WorldPackImportResult) => void
}) {
  const [recommendedPack, setRecommendedPack] = useState<RecommendedWorldPack | null>(null)
  const [recommendedLoading, setRecommendedLoading] = useState(true)
  const [recommendedError, setRecommendedError] = useState('')
  const loadRecommended = useCallback(async () => {
    try {
      const result = await api.listRecommendedWorldPacks()
      setRecommendedPack(result.items[0] ?? null)
      setRecommendedError('')
      if (result.items.length === 0) setRecommendedError('当前没有可用的推荐世界包。')
    } catch (reason) {
      setRecommendedError(reason instanceof Error ? reason.message : '暂时无法读取推荐世界包。')
    } finally {
      setRecommendedLoading(false)
    }
  }, [])
  useEffect(() => {
    let active = true
    void Promise.resolve().then(() => { if (active) void loadRecommended() })
    return () => { active = false }
  }, [loadRecommended])

  return (
    <section className="library-page page-enter">
      <div className="library-headline">
        <div className="headline-row">
          <div><h1>世界库</h1><p className="page-intro">从设定包创建新世界，或继续已有存档。</p></div>
          <button className="button button-primary" onClick={() => onCreate()}><Icon name="plus" size={17} />创建世界</button>
        </div>
      </div>
      <div className="section-heading-row">
        <h2 className="section-title">本地存档</h2>
        {loading && <span className="subtle-label" role="status">正在同步…</span>}
      </div>
      {loading ? <div className="world-grid"><div className="world-skeleton" /><div className="world-skeleton" /></div> : error ? <InlineState icon="cloud-off" title="暂时无法载入世界库" description={errorMessage(error)} action={<button className="button button-secondary" onClick={onRetry}>重新连接</button>} /> : worlds.length === 0 ? <div className="empty-library"><div className="empty-orbit"><span className="empty-orbit-core" /><i /><i /><i /></div><div className="empty-library-copy"><div className="empty-kicker">静候第一段历史</div><h3>这里还没有世界。</h3><p>创建流程会从后台可用的设定包开始。创建后，世界状态由本地引擎保存与推进。</p><button className="button button-primary" onClick={() => onCreate()}><Icon name="plus" size={16} />创建第一个世界</button></div><div className="empty-library-foot"><span><Icon name="shield" size={14} />数据保存在本机</span><span>·</span><span>当前可用设定包 {packs.length}</span></div></div> : <div className="world-grid">{worlds.map((world, index) => <WorldCard key={world.world_id} world={world} index={index}
        lastPlayedBranchId={lastPlayedBranchIds[world.world_id] ?? null}
        onContinue={(branchId) => onSelect(world.world_id, branchId)}
        onOpenDefault={() => onSelect(world.world_id, world.active_branch_id)} />)}</div>}
      {!loading && !error && worlds.length === 0 && <FirstWorldSetup onCreate={() => onCreate()} />}
      <RecommendedWorldPackPanel recommendation={recommendedPack} loading={recommendedLoading} error={recommendedError}
        onRetry={() => { setRecommendedLoading(true); setRecommendedError(''); void loadRecommended() }} onCreated={onRecommendedWorldCreated} />
      {!loading && packs.length > 0 && <section aria-label="从背景开局" className="library-pack-openings">
        <h2 className="section-title">从背景开局</h2>
        <div className="world-grid">{packs.slice(0, 3).map(pack =>
          <button key={pack.pack_id} type="button" className="world-card world-card-body" onClick={() => onCreate(pack.pack_id)}>
            <strong>{pack.title}</strong>
            {(pack.subtitle || pack.summary) && <span>{pack.subtitle || pack.summary}</span>}
          </button>
        )}</div>
      </section>}
      <WorldPackImport connecting={loading} onImported={onRetry} />
      <details className="library-restore-drawer">
        <summary>高级：从本地备份归档（.webackup）恢复独立副本</summary>
        <div className="library-restore-body"><BackupPreview /></div>
      </details>
      <div className="library-bottom-row"><div className="library-note"><span className="note-mark">✳</span><span><strong>存档保存在本机。</strong> 允许云端模型时，生成请求可能发送玩家输入和当前任务获准使用的世界内容。可在「模型与运行」查看目的地和调整权限。</span></div><button className="text-button" onClick={() => onCreate()}>浏览可用设定包 <Icon name="arrow-right" size={15} /></button></div>
    </section>
  )
}

function WorldCard({ world, index, lastPlayedBranchId, onContinue, onOpenDefault }: {
  world: World
  index: number
  lastPlayedBranchId: string | null
  onContinue: (branchId: string) => void
  onOpenDefault: () => void
}) {
  const [expanded, setExpanded] = useState(false)
  const updatedLabel = world.last_updated_at ? new Date(world.last_updated_at).toLocaleString() : '更新时间未知'
  const previewBranchId = lastPlayedBranchId ?? world.active_branch_id

  return <article className={`world-card world-card-${index % 3}`}>
    <div className="world-card-art" aria-hidden="true">
      <div className="card-art-grid" /><div className="card-land" /><div className="card-moon" />
    </div>
    <div className="world-card-body">
      <div className="world-card-meta"><span className={`status-tag status-${world.status}`}>{worldStatusLabel(world.status)}</span><time className="world-card-date" dateTime={world.last_updated_at ?? undefined}>{updatedLabel}</time></div>
      <h3>{world.title}</h3>
      <div className="world-card-footer"><span>分支：{world.active_branch_label || '当前分支'}</span><span>世界时间 {world.current_tick}</span></div>
      <div className="world-card-branch-actions">
        {lastPlayedBranchId && <button type="button" className="button button-primary" onClick={() => onContinue(lastPlayedBranchId)}>
          <Icon name="arrow-up-right" size={15} />继续上次游玩
        </button>}
        <button type="button" className="button button-secondary" onClick={onOpenDefault} disabled={!world.active_branch_id}>
          打开默认分支
        </button>
      </div>
      <button type="button" className="text-button world-card-expand" aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}>{expanded ? '收起角色与地点' : lastPlayedBranchId ? '预览上次游玩分支' : '预览默认分支'}</button>
      {expanded && <div className="world-card-detail" aria-live="polite">
        {previewBranchId
          ? <BranchPreview key={`${world.world_id}:${previewBranchId}:${world.state_version}`}
              worldId={world.world_id} branchId={previewBranchId} />
          : <p>当前没有可读取的活动分支。</p>}
      </div>}
    </div>
  </article>
}

function BranchPreview({ worldId, branchId }: { worldId: string; branchId: string }) {
  const [result, setResult] = useState<{ view: Awaited<ReturnType<typeof api.worldView>> } | { error: string } | null>(null)
  useEffect(() => {
    let active = true
    void api.worldView(worldId, branchId, 'player').then((view) => {
      if (active) setResult({ view })
    }).catch((reason) => {
      if (active) setResult({ error: errorMessage(reason) })
    })
    return () => { active = false }
  }, [worldId, branchId])

  if (!result) return <p role="status">正在读取当前分支的可见角色信息…</p>
  if ('error' in result) return <p role="alert">{result.error}</p>
  const state = result.view.state
  const player = state.player_id ? state.entities[state.player_id] : undefined
  const place = player?.location_id ? state.entities[player.location_id] : undefined
  return <>
    <p><strong>分支：</strong>{result.view.branch.label || result.view.branch.branch_id.slice(0, 8)}</p>
    <p><strong>世界时间：</strong>{result.view.branch.current_tick}</p>
    <p><strong>当前角色：</strong>{player?.name ?? '当前分支没有可见的玩家角色'}</p>
    {player?.location_id && <p><strong>当前地点：</strong>{place?.name ?? '地点信息不可用'}</p>}
    <small>仅显示本账户当前分支的玩家视角。</small>
  </>
}
