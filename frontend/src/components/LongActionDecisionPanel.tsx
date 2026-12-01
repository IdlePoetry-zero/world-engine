import type { JobDecision } from '../api/client'
import { Icon } from './Icon'

type PendingChoice = { requestId: string; optionId: string } | null

export function LongActionDecisionPanel({ decisions, loading, loadError, busyKey, pendingChoice, actionError, onRetry, onChoose }: {
  decisions: JobDecision[]
  loading: boolean
  loadError: string | null | undefined
  busyKey: string | null
  pendingChoice: PendingChoice
  actionError: string | null
  onRetry: () => void
  onChoose: (decision: JobDecision, optionId: string) => void
}) {
  return <div className="long-action-decisions" aria-label="待处理的玩家选择">
    <strong>需要你的选择</strong>
    {loading ? <p role="status" aria-live="polite"><Icon name="spinner" size={13} />正在读取后端提供的选项…</p>
      : loadError ? <div className="long-action-decision-error" role="alert"><span>{loadError}</span><button type="button" className="text-button" onClick={onRetry}>重试读取</button></div>
        : decisions.length ? decisions.map((decision) => <div className="long-action-decision" key={decision.request_id}>
          <h3>{decision.title}</h3>
          {decision.options.length ? <div className="long-action-decision-options">{decision.options.map((option) => {
            const key = `${decision.request_id}:${option.option_id}`
            const unresolvedChoice = pendingChoice?.requestId === decision.request_id
            return <button type="button" className="long-action-decision-option" key={option.option_id}
              onClick={() => onChoose(decision, option.option_id)}
              disabled={Boolean(busyKey) || Boolean(unresolvedChoice && pendingChoice?.optionId !== option.option_id)}>
              <span><strong>{option.label}</strong><small>{option.effect_summary}</small></span>
              {busyKey === key ? <Icon name="spinner" size={14} /> : <Icon name="arrow-right" size={14} />}
            </button>
          })}</div> : <p role="status">后端尚未返回可选项。</p>}
        </div>) : <p role="status">当前没有由玩家处理的待决选项。此任务仍处于等待状态。</p>}
    {actionError && <p className="long-action-decision-error" role="alert">提交选择失败：{actionError}。可重试相同选项，以保持请求一致。</p>}
    <small>仅显示后端返回、由玩家处理的待决选项。</small>
  </div>
}
