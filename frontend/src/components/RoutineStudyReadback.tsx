import type { RoutineStudyProgress } from '../api/client'
import { parseExactWorldTick, formatWorldDuration, formatWorldRelativeTick } from '../worldTime'

const skillLabels: Record<string, string> = {
  'skill.agriculture': '农业',
  'skill.care': '照护',
  'skill.cultivation_practice': '修习',
  'skill.investigation': '调查',
  'skill.local_knowledge': '地方知识',
  'skill.mediation': '调解',
  'skill.navigation': '导航',
  'skill.repair': '维修',
  'skill.research': '研究',
  'skill.social': '社交',
}

function safeCount(value: number): string {
  return Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString('zh-HK') : '—'
}

export function RoutineStudyReadback({ progress, daySeconds, yearDays }: {
  progress: RoutineStudyProgress
  daySeconds: number
  yearDays: number
}) {
  const trainingDuration = Number.isSafeInteger(progress.training_seconds) && progress.training_seconds >= 0
    ? formatWorldDuration(BigInt(progress.training_seconds), daySeconds, yearDays)
    : '无法精确读取'
  const nextTick = progress.next_study_tick === null ? null : parseExactWorldTick(progress.next_study_tick)

  return <section className="long-action-target-progress routine-study-readback" aria-label="实际学习训练进度">
    <h3>实际学习训练进度</h3>
    <div className="long-action-target-line"><span>技能</span><strong>{skillLabels[progress.skill_id] ?? progress.skill_id}</strong></div>
    <div className="long-action-target-line"><span>已完成场次</span><strong>{safeCount(progress.completed_sessions)} / {safeCount(progress.planned_sessions)}</strong></div>
    <div className="long-action-target-line"><span>错过场次</span><strong>{safeCount(progress.missed_sessions)}</strong></div>
    <div className="long-action-target-line"><span>已记录训练时长</span><strong>{trainingDuration}</strong></div>
    <div className="long-action-target-line"><span>已获得经验</span><strong>+{safeCount(progress.experience_gained)}</strong></div>
    {progress.next_study_tick !== null && <div className="long-action-target-line"><span>下次安排</span><strong>{formatWorldRelativeTick(nextTick, daySeconds, yearDays)}</strong></div>}
    <small>场次、训练时长和经验只按已登记的训练事件统计；日常安排文字本身不计作已完成学习。</small>
  </section>
}
