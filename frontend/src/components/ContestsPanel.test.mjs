import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('../..', import.meta.url))
const server = await createServer({
  root,
  configFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false },
})
after(() => server.close())

const { ContestsPanel } = await server.ssrLoadModule('/src/components/ContestsPanel.tsx')

test('contest panel shows public entry requirements before the player qualifies', () => {
  const markup = renderToStaticMarkup(createElement(ContestsPanel, {
    worldId: 'world',
    branchId: 'branch',
    actorId: 'player',
    version: '0',
    options: [{
      definition_id: 'shrine-contest',
      title: '博丽神社的符卡切磋',
      terms: '双方先约定招式与轮数；切磋不造成伤害。',
      can_invite: false,
      qualification: {
        challenge_id: 'declaration',
        title: '博丽神社的符卡声明',
        description: '说明自拟符卡的名称和约定的胜负边界。',
        skill_label: '符卡声明',
        pass_level: '12',
        requires_pass_level: true,
        completion_required: true,
        public_details_available: true,
        fee: null,
      },
      opponents: [{ id: 'reimu', name: '灵梦' }],
      routines: [{ key: 'boundary-line', title: '展界线' }],
      recent: [],
    }],
    onRefresh() {},
  }))

  for (const text of [
    '博丽神社的符卡切磋', '参赛前提', '博丽神社的符卡声明', '符卡声明 ≥ 12',
    '本地规则说明赛制，不代表任何在场人物已经同意', '受邀者可以确认或婉拒',
    '完成上述参赛前提后即可发出邀约',
  ]) assert.ok(markup.includes(text), text)
  assert.ok(!markup.includes('>发出邀约</button>'))
})
