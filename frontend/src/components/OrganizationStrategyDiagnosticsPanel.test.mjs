import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())
const { OrganizationStrategyDiagnosticsPanel } = await server.ssrLoadModule('/src/components/OrganizationStrategyDiagnosticsPanel.tsx')

const diagnostic = {
  organization_id: 'organization-1',
  organization_name: '河岸互助会',
  strategy_id: 'strategy-1',
  strategy_title: '改善当地服务',
  as_of_tick: 90_000,
  schedule: {
    first_review_tick: 36_000,
    review_interval_ticks: 172_800,
    max_reviews: 4,
    completed_reviews: 1,
    next_review_tick: 60_000,
    review_due: true,
  },
  recorded_previous_review: {
    source: 'persisted_review_receipt',
    record: {
      strategy_id: 'strategy-1',
      organization_id: 'organization-1',
      review_index: 1,
      reviewed_tick: 45_000,
      reason: 'insufficient_resources',
      selected_goal_id: 'goal-1',
      goal_evaluations: [{
        goal_id: 'goal-1',
        action_kind: 'provide_existing_supply',
        priority: 1,
        conditions: [{
          condition_id: 'funds',
          kind: 'source_balance_at_least',
          satisfied: false,
          threshold: '500',
          observed_balance: '300',
        }],
        conditions_satisfied: false,
        source_account_id: 'account-1',
        observed_source_balance: '300',
        required_source_balance: '500',
        action_fundable: false,
      }],
    },
  },
  current_assessment: {
    source: 'current_state_re_evaluation',
    as_of_tick: 90_000,
    organization_active: true,
    authority: {
      charter_clause_present: true,
      authority_tag_present: true,
      authorized_actor_present: true,
      governance_revision: 3,
    },
    findings: [
      {
        code: 'previous_review_feedback',
        title: '改善当地服务',
        evidence: {
          expected_feedback: '服务已提供',
          observed_feedback: '仍待落实',
          condition_satisfied: false,
          source: 'persisted_review_receipt',
          review_index: 1,
          reviewed_tick: 45_000,
          reason: 'insufficient_resources',
          selected_goal_id: 'goal-1',
        },
      },
      {
        code: 'timing_mismatch',
        title: '改善当地服务',
        evidence: { source: 'current_state_re_evaluation', valid_from_tick: 100_000 },
      },
      {
        code: 'unknown',
        title: '确认服务对象',
        evidence: { reason: 'candidate_evaluation_unresolved' },
      },
    ],
    goals: [{
      goal_id: 'goal-1',
      title: '提供社区服务',
      action_kind: 'provide_existing_supply',
      conditions_satisfied: false,
      action_available: false,
      evaluation: {
        action_kind: 'provide_existing_supply',
        conditions: [{ condition_id: 'need', kind: 'local_service_demand_exists', satisfied: false }],
        conditions_satisfied: false,
        action_fundable: false,
      },
      findings: [{
        code: 'unknown',
        title: '提供社区服务',
        evidence: { reason: 'conditions_not_satisfied', source: 'current_state_re_evaluation' },
      }],
    }],
  },
}

function render(value = diagnostic) {
  return renderToStaticMarkup(createElement(OrganizationStrategyDiagnosticsPanel, {
    diagnostic: value,
    daySeconds: 86_400,
    yearDays: 360,
  }))
}

test('author diagnostics separates the saved review from the current reevaluation', () => {
  const html = render()
  for (const text of [
    '组织策略诊断', '河岸互助会', '上次已保存复审', '当时可用资源不足', '第 1 次',
    '当前状态重评', '已到计划复审时点', '本次评估纳入了上次复审反馈',
    '已保存的上次复审回执', '当前时点不符合这项登记目标的时机条件',
    '未知不等于条件已满足，也不等于条件必然不满足', '动作资源检查',
  ]) assert.ok(html.includes(text), text)
  assert.ok(!html.includes('persisted_review_receipt'))
  assert.ok(!html.includes('previous_review_action_feedback_is'))
})

test('an organization without a registered strategy gets an explicit empty explanation', () => {
  const html = render(null)
  assert.ok(html.includes('当前组织没有登记的自主策略'))
  assert.ok(!html.includes('当前状态重评依据世界时点'))
})
