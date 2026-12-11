import type { SimulationProgress } from '../api/client'
import { Icon } from './Icon'

const stageLabels: Record<SimulationProgress['stage'], string> = {
  waiting_model_decision: '等待模型决策',
  replaying: '正在确定性重放',
  waiting_player_authorization: '等待玩家授权',
}

export function SimulationProgressCard({ progress, compact = false }: { progress: SimulationProgress; compact?: boolean }) {
  const processed = Math.max(0, progress.processed_beats)
  const pending = Math.max(0, progress.pending_beats)
  const total = processed + pending
  const percent = total > 0 ? Math.min(100, (processed / total) * 100) : 0
  return <div className={`simulation-progress-card${compact ? ' compact' : ''}`} aria-live="polite">
    <div className="simulation-progress-heading">
      <span><Icon name="activity" size={14} />{stageLabels[progress.stage]}</span>
      <strong>{progress.current_date}</strong>
    </div>
    <div className="simulation-progress-counts">
      <span>已处理 <strong>{processed}</strong></span><span>待处理 <strong>{pending}</strong></span>
    </div>
    {total > 0 && <progress max={100} value={percent} aria-label={`已处理 ${processed} 个节拍，尚有 ${pending} 个待处理`} />}
    {!compact && <small>世界 tick {progress.current_tick}</small>}
  </div>
}
