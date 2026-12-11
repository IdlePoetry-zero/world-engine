import { Icon } from './Icon'
import { LongActionJobControls } from './LongActionJobControls'
import { type LongActionProps } from './longActionTypes'
import { longJobStatusLabel, formatUpdatedAt } from './longActionValues'
import { useLongActionJobs } from './useLongActionJobs'
import { useLongActionPlan } from './useLongActionPlan'
import { LongActionOverview } from './LongActionOverview'
import { LongActionForm } from './LongActionForm'
import './JourneyRoute.css'
export type { TravelDraftControls } from './longActionTypes'

export function LongActionPanel(props: LongActionProps) {
  const status = useLongActionJobs(props)
  const plan = useLongActionPlan(props, status)
  const {
    profile, profileLoading, profileError,
  } = props
  const {
    scopeKey, setSelectedJob, setListAttempt, submission, submissionError, submitting, controlBusy, jobs,
    jobsLoading, jobsError, currentJob, activeJob, retrySubmission, control, controlActions,
  } = status
  const {
    structuralItineraryPauseCount, otherBlockingJobCount, canReplaceStructuralItineraryPause,
    canSubmitReplacementItinerary,
  } = plan

  return (
    <section className="long-action-panel" aria-labelledby="long-action-title">
      <LongActionOverview source={props} status={status} plan={plan} />
      <LongActionForm source={props} status={status} plan={plan} />
      <div className="long-action-footer">
        <span><Icon name="shield" size={12} />速度与推演深度分别使用当前运行设置，不会因时长自动降低。</span>
        {profileLoading ? <span className="long-action-profile">读取速度 / 深度…</span> : profile ? <span className="long-action-profile">{profile.speed} · {profile.depth}</span> : <span className="long-action-profile error">{profileError ?? '运行设置不可用'}</span>}
      </div>
      <div className="long-action-history">
        <label htmlFor="long-action-job">本分支行动</label>
        {jobsLoading ? <span className="long-action-list-note">正在读取…</span> : jobsError ? <div className="long-action-list-error"><span>{jobsError}</span><button className="text-button" onClick={() => setListAttempt((attempt) => attempt + 1)}>重试</button></div> : jobs.length ? <select id="long-action-job" value={currentJob?.job_id ?? ''} onChange={(event) => setSelectedJob(event.target.value ? { key: scopeKey, id: event.target.value, manual: true } : null)} aria-label="选择本分支时间推进任务">
          {jobs.map((job) => <option key={job.job_id} value={job.job_id}>{job.job_type === 'simulation.world_advance' ? '全世界快进' : '角色行动'} · {longJobStatusLabel(job.status)} · {job.job_id.slice(0, 8)} · {formatUpdatedAt(job.updated_at)}</option>)}
        </select> : <span className="long-action-list-note">暂无记录</span>}
        <LongActionJobControls actions={controlActions} currentJob={currentJob} controlBusy={controlBusy}
          jobsLoading={jobsLoading} onControl={control} onRefresh={() => setListAttempt((attempt) => attempt + 1)} />
      </div>
      {submissionError && <div className="long-action-submit-error" role="alert">
        <span>{submissionError}</span>
        {submission && <button className="button button-secondary button-small" onClick={retrySubmission} disabled={submitting}>使用相同请求安全重试</button>}
      </div>}
      {activeJob && !submission && !canSubmitReplacementItinerary && <p className="long-action-lock-note">
        {otherBlockingJobCount > 0 && structuralItineraryPauseCount > 0
          ? `本分支另有 ${otherBlockingJobCount} 项未结束行动阻止提交；请先完成、暂停、取消或回应其他任务。${structuralItineraryPauseCount} 项路线状态暂停行程会继续保留。`
          : canReplaceStructuralItineraryPause
            ? `选择一条完整且连续的替代路线后，可提交新行程并保留 ${structuralItineraryPauseCount} 项旧暂停记录及已抵达回执。`
            : '本分支已有未结束的长时间行动；请先处理上方任务，再提交新的计划。'}
      </p>}
      {canSubmitReplacementItinerary && <p className="long-action-lock-note">提交替代行程会建立独立任务；旧记录保持暂停。只有原路线条件恢复、角色回到原定下一段起点且未超过原时限时，旧任务才可继续；已抵达路段回执保留。</p>}
      {!profile && !profileLoading && <p className="long-action-lock-note">读取运行设置失败时不会提交行动。</p>}
    </section>
  )
}
