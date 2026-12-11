import type { JobStatusRecord } from '../api/client'
import { Icon } from './Icon'

type Action = 'pause' | 'resume' | 'cancel'

export function LongActionJobControls({ actions, currentJob, controlBusy, jobsLoading, onControl, onRefresh }: {
  actions: Action[]
  currentJob: JobStatusRecord | null
  controlBusy: Action | null
  jobsLoading: boolean
  onControl: (action: Action) => void
  onRefresh: () => void
}) {
  return <div className="long-action-actions" aria-label="行动控制">
    {actions.map((action) => <button key={action} className={`button ${action === 'cancel' ? 'button-danger' : 'button-secondary'} button-small`}
      onClick={() => onControl(action)} disabled={Boolean(controlBusy)}>
      {controlBusy === action ? <Icon name="spinner" size={13} /> : <Icon name={action === 'pause' ? 'clock' : action === 'resume' ? 'arrow-right' : 'close'} size={13} />}
      {action === 'pause' ? '暂停' : action === 'resume' ? resumeLabel(currentJob?.reason_code) : '取消'}
    </button>)}
    <button className="icon-button long-action-refresh" title="重新读取行动状态" aria-label="重新读取行动状态" onClick={onRefresh} disabled={jobsLoading}>
      <Icon name="refresh" size={14} />
    </button>
  </div>
}

function resumeLabel(reason: string | null | undefined): string {
  return reason === 'background_deprivation_pending' || reason === 'background_deprivation_boundary' ? '重试推进' : '继续'
}
