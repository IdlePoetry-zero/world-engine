import { useState } from 'react'
import {
  api,
  type RecommendedWorldPack,
  type RecommendedWorldPackOpening,
  type WorldPackImportResult,
  type WorldPackPlayerSetup,
} from '../api/client'
import { errorMessage } from '../utils'
import { Icon } from './Icon'
import './RecommendedWorldPackPanel.css'

const pendingImportKeys = new Map<string, string>()

export function RecommendedWorldPackPanel({
  recommendation,
  loading,
  error,
  onRetry,
  onCreated,
}: {
  recommendation: RecommendedWorldPack | null
  loading: boolean
  error: string
  onRetry: () => void
  onCreated: (world: WorldPackImportResult) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const [openingId, setOpeningId] = useState('')
  const [playerSetup, setPlayerSetup] = useState<WorldPackPlayerSetup>({})
  const [importing, setImporting] = useState(false)
  const [failure, setFailure] = useState('')

  const selectedOpening = recommendation?.story_openings.find((opening) => opening.opening_id === openingId)
    ?? recommendation?.story_openings[0]
  const profiles = selectedOpening?.player_profiles ?? []
  const selectedProfile = profiles.find((profile) => profile.profile_id === playerSetup.profile_id) ?? profiles[0]

  function selectOpening(opening: RecommendedWorldPackOpening) {
    setOpeningId(opening.opening_id)
    setPlayerSetup({ profile_id: opening.player_profiles?.[0]?.profile_id })
    setFailure('')
  }

  async function startWorld() {
    if (!recommendation || !selectedOpening || !recommendation.can_import || importing) return
    const name = playerSetup.name?.trim()
    const description = playerSetup.description?.trim()
    const setup = selectedProfile || name || description ? {
      profile_id: selectedProfile?.profile_id,
      name: name || undefined,
      description: description || undefined,
    } : undefined
    const keyData = JSON.stringify([recommendation.recommendation_id, recommendation.version,
      selectedOpening.opening_id, setup ?? null])
    const key = pendingImportKeys.get(keyData) ?? crypto.randomUUID()
    pendingImportKeys.set(keyData, key)
    setImporting(true)
    setFailure('')
    try {
      const created = await api.importRecommendedWorldPack(
        recommendation.recommendation_id, selectedOpening.opening_id, setup, key,
      )
      if (pendingImportKeys.get(keyData) === key) pendingImportKeys.delete(keyData)
      onCreated(created)
    } catch (reason) {
      setFailure(errorMessage(reason))
    } finally {
      setImporting(false)
    }
  }

  return (
    <section className="recommended-world-panel" aria-labelledby="recommended-world-heading">
      <div className="recommended-world-card">
        <div className="recommended-world-copy">
          <span className="recommended-world-kicker"><Icon name="spark" size={14} />推荐初始世界包</span>
          <h2 id="recommended-world-heading">幻想乡典藏版</h2>
          <p>{recommendation?.description ?? '选择一个篇章和玩家身份，直接创建可游玩的新世界。'}</p>
          {recommendation && <span className="recommended-world-version">
            {recommendation.package_title} · {recommendation.version}
          </span>}
          {loading && <span className="recommended-world-status" role="status">正在读取章节与身份选项…</span>}
          {error && <div className="recommended-world-error" role="alert">
            <span>{error}</span><button type="button" className="text-button" onClick={onRetry}>重试</button>
          </div>}
          {recommendation && !recommendation.can_import && <div className="recommended-world-error" role="status">
            {recommendation.blockers.join('；') || '此推荐世界包暂时不可用。'}
          </div>}
        </div>
        <button
          type="button"
          className="button button-primary recommended-world-open"
          disabled={loading || !recommendation?.can_import}
          aria-expanded={expanded}
          onClick={() => { setExpanded((value) => !value); setFailure('') }}
        >
          <Icon name="arrow-up-right" size={16} />{expanded ? '收起选项' : '选择章节并开始'}
        </button>
      </div>

      {expanded && recommendation?.can_import && <div className="recommended-world-form">
        <fieldset disabled={importing}>
          <label className="author-simple-field">
            <span>开局章节</span>
            <select value={selectedOpening?.opening_id ?? ''} onChange={(event) => {
              const next = recommendation.story_openings.find((opening) => opening.opening_id === event.currentTarget.value)
              if (next) selectOpening(next)
            }}>
              <option value="" disabled>选择篇章</option>
              {recommendation.story_openings.map((opening) => <option key={opening.opening_id} value={opening.opening_id}>{opening.title}</option>)}
            </select>
          </label>
          {selectedOpening && <div className="recommended-world-opening-info">
            <strong>{selectedOpening.title}</strong>
            <p>{selectedOpening.position}</p>
            {selectedOpening.opening_state?.place_name && <span>开场地点：{selectedOpening.opening_state.place_name}</span>}
            {selectedOpening.known_history.length > 0 && <details>
              <summary>查看开局已知历史</summary>
              <ul>{selectedOpening.known_history.map((item, index) => <li key={index}>{item}</li>)}</ul>
            </details>}
          </div>}
          {profiles.length > 0 && <>
            <label className="author-simple-field">
              <span>玩家身份</span>
              <select value={selectedProfile?.profile_id ?? ''} onChange={(event) => {
                const profileId = event.currentTarget.value
                setPlayerSetup((current) => ({ ...current, profile_id: profileId }))
              }}>
                {profiles.map((profile) => <option key={profile.profile_id} value={profile.profile_id}>{profile.title}</option>)}
              </select>
            </label>
            {selectedProfile && <p className="recommended-world-profile-info">
              {selectedProfile.description} {selectedProfile.food_requirement === 'not_required' ? '此身份无需普通食物。' : ''}
            </p>}
            <label className="author-simple-field">
              <span>角色姓名 <small>可选，最多 80 字</small></span>
              <input type="text" maxLength={80} value={playerSetup.name ?? ''} placeholder={selectedOpening?.opening_state?.player_name ?? undefined}
                onChange={(event) => {
                  const name = event.currentTarget.value
                  setPlayerSetup((current) => ({ ...current, name }))
                }} />
            </label>
            <label className="author-simple-field">
              <span>身份描述 <small>可选，最多 240 字</small></span>
              <textarea rows={2} maxLength={240} value={playerSetup.description ?? ''}
                onChange={(event) => {
                  const description = event.currentTarget.value
                  setPlayerSetup((current) => ({ ...current, description }))
                }} />
            </label>
          </>}
        </fieldset>
        {failure && <p className="character-create-error" role="alert">{failure}</p>}
        <div className="character-preview-actions">
          <button className="button button-primary" type="button"
            disabled={!selectedOpening || importing || !recommendation.can_import}
            onClick={() => void startWorld()}>
            {importing ? '正在创建世界…' : '开始游玩'}
          </button>
        </div>
      </div>}
    </section>
  )
}
