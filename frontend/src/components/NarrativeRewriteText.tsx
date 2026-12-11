import { useRef, useState, type RefObject } from 'react'
import { api, type GameMessage, type NarrativeRewriteStyle, type NarrativeRewrites } from '../api/client'
import { errorMessage } from '../utils'
import { NarrativeText } from './NarrativeText'

const rewriteStyles = ['concise', 'literary'] as const
const rewriteStyleLabels: Record<NarrativeRewriteStyle, string> = { concise: '简洁', literary: '文学' }
export function NarrativeRewriteText({ worldId, source, original, scopeRevision }: {
  worldId: string
  source: NonNullable<GameMessage['rewriteSource']>
  original: string
  scopeRevision: RefObject<number>
}) {
  const [rewrites, setRewrites] = useState<NarrativeRewrites>({})
  const [selectedStyle, setSelectedStyle] = useState<NarrativeRewriteStyle | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inFlight = useRef(false)
  const available = { ...source.rewrites, ...rewrites }

  const chooseStyle = async (style: NarrativeRewriteStyle) => {
    if (inFlight.current) return
    setError(null)
    if (available[style]) {
      setSelectedStyle(style)
      return
    }

    const scope = scopeRevision.current
    inFlight.current = true
    setPending(true)
    try {
      const result = await api.rewriteNarrative(worldId, source.requestId, style)
      if (scope !== scopeRevision.current) return
      if (result.narrative_id !== source.requestId || result.style !== style || result.world_effect !== false || !result.content.trim()) {
        throw new Error('服务器返回的改写结果与请求不一致。')
      }
      setRewrites((current) => ({ ...current, [style]: result.content }))
      setSelectedStyle(style)
    } catch (reason) {
      if (scope === scopeRevision.current) setError(errorMessage(reason))
    } finally {
      inFlight.current = false
      if (scope === scopeRevision.current) setPending(false)
    }
  }

  return <>
    {selectedStyle && <div className="message-meta"><span>{rewriteStyleLabels[selectedStyle]}改写</span></div>}
    <NarrativeText text={(selectedStyle ? available[selectedStyle] : original) ?? original} />
    <div className="message-references" role="group" aria-label="回复改写">
      {rewriteStyles.some((style) => available[style]) && <button type="button" className="text-button" aria-pressed={selectedStyle === null} disabled={pending} onClick={() => { setSelectedStyle(null); setError(null) }}>查看原文</button>}
      {rewriteStyles.map((style) => <button key={style} type="button" className="text-button" aria-pressed={selectedStyle === style} disabled={pending} onClick={() => { void chooseStyle(style) }}>
        {available[style] ? '查看' : ''}{rewriteStyleLabels[style]}改写
      </button>)}
      {pending && <span role="status">正在改写…</span>}
    </div>
    {error && <p role="alert">改写失败。{error}</p>}
  </>
}
