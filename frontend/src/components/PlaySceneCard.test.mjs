import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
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
const { clearSceneDraftDialogueTarget, sceneContinuityDraft, sceneFollowupDraft, sceneObservationDraft, sceneObservationFocusId, scenePersonLifeQuestionDraft } = await server.ssrLoadModule('/src/sceneDraft.ts')
const { PlaySceneCard } = await server.ssrLoadModule('/src/components/PlaySceneCard.tsx')
const { OccupationsPanel } = await server.ssrLoadModule('/src/components/OccupationsPanel.tsx')

const projection = {
  player_id: 'player',
  calendar: { day_seconds: 72_000, year_days: 360 },
  entities: {
    player: { id: 'player', kind: 'character', name: '行者', location_id: 'market', status: 'active', components: { inner_state: { mood: '心怀期待' } } },
    clerk: { id: 'clerk', kind: 'character', name: '店员', location_id: 'market', status: 'active', components: { inner_state: { mood: '有些疲惫' } } },
    distant: { id: 'distant', kind: 'character', name: '远方的人', location_id: 'station', status: 'active', components: { inner_state: { mood: '远方心境' } } },
    market: { id: 'market', kind: 'place', name: '市集', components: { macro_state: {
      prosperity: 62, order: 48, tension: 31, cultural_shift: 12,
      clocks: [{ title: '河堤修缮', category: 'infrastructure', progress: 2, segments: 6, consequence_summary: '未来可能发生的事' }],
      world_scars: [{ title: '旧桥坍塌', summary: '市集往来的桥梁已坍塌。', applied_tick: '72300' }],
    } } },
    station: { id: 'station', kind: 'place', name: '车站', components: { macro_state: { clocks: [{ title: '不应显示的远方进程', progress: 1, segments: 4 }] } } },
  },
  resources: {},
  relations: [
    { from_id: 'player', to_id: 'clerk', label: 'close_friend', label_display: '挚友', dimensions: { gratitude: 6 } },
    { from_id: 'player', to_id: 'distant', label: 'enemy', label_display: '远方仇敌' },
  ],
  knowledge: [],
  goals: [
    { id: 'active', title: '找到失物', status: 'active' },
    { id: 'closed', title: '归还借书', status: 'succeeded' },
  ],
  available_case_anchors: [{ anchor_id: 'note', case_id: 'case', title: '未签名的便条', brief: '便条落在柜台边。' }],
  scene_opportunities: [{
    opportunity_id: 'sale',
    title: '摊位打烊前询价',
    contact_name: '店员',
    place_name: '市集',
    deadline_tick: '72300',
    known_cost: '往返至少半小时',
    possible_impact: '可能在打烊前留下报价',
    draft: { mode: 'roleplay', text: '这件商品怎么卖？' },
  }],
  travel_options: [{ route_id: 'local', destination_name: '车站', travel_ticks: '72600' }],
}

function render(state, props = {}) {
  return renderToStaticMarkup(createElement(PlaySceneCard, {
    state,
    loading: false,
    viewError: false,
    canPrepareQuery: true,
    canPrepareAction: true,
    canPlanRoute: true,
    onPrepareDraft() {},
    onPrepareAction() {},
    onPlanRoute() {},
    onOpenInvestigation() {},
    onOpenJourney() {},
    onOpenComposer() {},
    ...props,
  }))
}

test('scene displays only known local mood, relationship labels and macro history', () => {
  const html = render(projection)
  assert.match(html, /场景层.*aria-pressed="true" aria-controls="[^"]+-present"/s)
  assert.match(html, /aria-controls="[^"]+-action"/)
  assert.match(html, /aria-controls="[^"]+-memory"/)
  assert.match(html, /id="[^"]+-present" class="play-scene-layer-panel" aria-label="此刻现场"[^>]*>/)
  assert.doesNotMatch(html.match(/<section id="[^"]+-present"[^>]*>/)?.[0] ?? '', /hidden=/)
  assert.match(html, /aria-label="行动与去处"[^>]*hidden=""/)
  assert.match(html, /aria-label="记忆与变化"[^>]*hidden=""/)
  for (const text of ['市集', '与店员交谈', '摊位打烊前询价', '准备交谈', '往返至少半小时',
    '可能在打烊前留下报价', '世界历第 1 年第 2 日 00:05:00', '未签名的便条',
    '建立私人案卷', '编辑调查行动', '找到失物', '车站', '1 日 10 分钟',
    '心境 · 心怀期待', '心境 · 有些疲惫', '繁荣', '62/100',
    '河堤修缮', '进度 2/6', '旧桥坍塌', '市集往来的桥梁已坍塌。']) assert.ok(html.includes(text), text)
  assert.ok(html.includes('关系 · 挚友'))
  assert.ok(html.includes('向店员问问近况'))
  assert.ok(html.includes('感激'))
  assert.ok(!html.includes('远方的人'))
  assert.ok(!html.includes('远方心境'))
  assert.ok(!html.includes('远方仇敌'))
  assert.ok(!html.includes('不应显示的远方进程'))
  assert.ok(!html.includes('未来可能发生的事'))
  assert.ok(!html.includes('归还借书'))
  assert.ok(!html.includes('当前状态'))
})

test('present people offer a non-leading, editable everyday conversation prompt', () => {
  const draft = scenePersonLifeQuestionDraft({ id: 'clerk-id', name: '店员' })
  assert.deepEqual(draft, {
    mode: 'roleplay',
    text: '我问「店员」：“最近过得怎么样？要是愿意，能聊聊你这几天亲自做过的一件事吗？”',
    source: { kind: 'person', id: 'clerk-id' },
    dialogueTargetId: 'clerk-id',
  })
  assert.match(render(projection), /向店员问问近况/)
})

test('the action layer retains a direct time-control entry when route submission is unavailable', () => {
  const html = render(projection, { canPlanRoute: false })
  assert.match(html, /时间推进与暂停/)
  assert.match(html, /自由输入/)
  const labelIndex = html.indexOf('时间推进与暂停')
  const buttonStart = html.lastIndexOf('<button', labelIndex)
  const buttonEnd = html.indexOf('</button>', labelIndex) + '</button>'.length
  assert.doesNotMatch(html.slice(buttonStart, buttonEnd), /disabled/)
})

test('scene return shows local people and follow-ups with source, date and a roleplay draft affordance', () => {
  const followup = {
    id: 'followup-1',
    person_id: 'clerk',
    person_name: '店员',
    summary: '她刚才提到有位戴蓝帽子的客人来过。',
    source_label: '刚才的交谈',
    tick: '72300',
    question: '那位戴蓝帽子的客人还说了什么？',
  }
  const html = render({ ...projection, scene_followups: [followup] })
  const peopleIndex = html.indexOf('在场人物')
  const followupsIndex = html.indexOf('可追问事项')
  const freeInputIndex = html.indexOf('自由输入')
  assert.ok(peopleIndex > -1 && followupsIndex > peopleIndex && freeInputIndex > -1 && freeInputIndex < peopleIndex)
  for (const text of ['她刚才提到有位戴蓝帽子的客人来过。', '来源 · 刚才的交谈',
    '世界历第 1 年第 2 日 00:05:00', '准备追问']) assert.ok(html.includes(text), text)
  assert.ok(!html.includes('那位戴蓝帽子的客人还说了什么？'))
  assert.ok(!html.includes('<blockquote>'))

  assert.deepEqual(sceneFollowupDraft(followup), {
    mode: 'roleplay',
    text: '那位戴蓝帽子的客人还说了什么？',
    source: { kind: 'followup', id: 'followup-1' },
    dialogueTargetId: 'clerk',
    dialogueContext: { kind: 'followup', id: 'followup-1' },
  })
})

test('continuity roleplay drafts bind a unique visible person and matter independently', () => {
  const draft = sceneContinuityDraft({
    id: 'matter-1', kind: 'public_change', title: '店员', summary: '店员在场。',
    people: [{ id: 'person-b', name: '店员', role: 'contact' }],
    followup: { mode: 'roleplay', text: '我问店员最近怎样。' },
  })
  assert.deepEqual(draft, {
    mode: 'roleplay', text: '我问店员最近怎样。', source: { kind: 'continuity', id: 'matter-1' },
    dialogueTargetId: 'person-b', dialogueContext: { kind: 'continuity', id: 'matter-1' },
  })
  const ambiguous = sceneContinuityDraft({
    id: 'matter-2', kind: 'public_change', title: '两位店员', summary: '两人都在场。',
    people: [{ id: 'person-a', name: '店员', role: 'participant' }, { id: 'person-b', name: '店员', role: 'contact' }],
    followup: { mode: 'roleplay', text: '我问店员最近怎样。' },
  })
  assert.equal(ambiguous.mode, 'ask_gm')
  assert.equal(ambiguous.dialogueTargetId, undefined)
})

test('clearing a prepared recipient keeps its source and text but explicitly revokes recipient binding', () => {
  const draft = {
    ...sceneFollowupDraft({ id: 'followup-1', person_id: 'clerk', question: '你还记得那张地图吗？' }),
    sceneKey: 'world:branch:player:market',
  }
  assert.deepEqual(clearSceneDraftDialogueTarget(draft), {
    mode: 'roleplay', text: '你还记得那张地图吗？',
    source: { kind: 'followup', id: 'followup-1' }, sceneKey: 'world:branch:player:market',
    dialogueTargetCleared: true,
  })
})

test('follow-ups are limited to people at the current place and old projections remain usable', () => {
  const followup = {
    id: 'followup-remote', person_id: 'distant', person_name: '远方的人', summary: '远方话题',
    source_label: '交谈', tick: '72300', question: '远方的问题？',
  }
  const html = render({ ...projection, scene_followups: [followup] })
  assert.match(html, /目前没有可追问事项/)
  assert.doesNotMatch(html, /远方话题|远方的问题|来源 · 交谈/)

  const oldHtml = render({ ...projection, scene_followups: undefined })
  assert.match(oldHtml, /自由输入.*在场人物.*可追问事项/s)
  assert.match(oldHtml, /目前没有可追问事项/)
})

test('a return revisit shows the departure period and currently visible observations only', () => {
  const revisit = {
    departed_tick: '72000',
    returned_tick: '72300',
    observations: [{ id: 'notice', title: '柜台边多了一张新告示。' }],
  }
  const html = render({ ...projection, scene_revisit: revisit })
  assert.match(html, /此次回访.*离开 世界历第 1 年第 2 日 00:00:00 · 返回 世界历第 1 年第 2 日 00:05:00/s)
  assert.match(html, /回来后仍能看到.*柜台边多了一张新告示。/s)

  const noObservationHtml = render({ ...projection, scene_revisit: { ...revisit, observations: [] } })
  assert.match(noObservationHtml, /此次回访.*离开 世界历第 1 年第 2 日 00:00:00 · 返回 世界历第 1 年第 2 日 00:05:00/s)
  assert.doesNotMatch(noObservationHtml, /回来后仍能看到|没有新的现场现象/)
})

test('visible scene changes become editable, player-only observation questions', () => {
  const observation = { id: 'notice-id', title: '柜台边多了一张新告示。', description: '告示上写着今晚停电检修。' }
  const html = render({ ...projection, local_ambient_observations: [{ ...observation, start_tick: '72300' }] })
  assert.match(html, /此刻可见的变化.*柜台边多了一张新告示.*告示上写着今晚停电检修.*问问这项变化/s)
  assert.deepEqual(sceneObservationDraft(observation), {
    mode: 'ask_gm',
    text: '我注意到「柜台边多了一张新告示。」：告示上写着今晚停电检修。根据我目前知道的情况，这是什么？',
    source: { kind: 'observation', id: 'notice-id' },
  })
  const focusedDraft = sceneObservationDraft(observation)
  assert.equal(sceneObservationFocusId(focusedDraft.source, focusedDraft.text, focusedDraft.text, 'ask_gm'), 'notice-id')
  assert.equal(sceneObservationFocusId(focusedDraft.source, focusedDraft.text, `${focusedDraft.text} 还有这个细节`, 'ask_gm'), undefined)
  assert.equal(sceneObservationFocusId(focusedDraft.source, focusedDraft.text, focusedDraft.text, 'roleplay'), undefined)
})

test('continuity adds a proved previous visit, return notices and known matters without exposing IDs', () => {
  const continuity = {
    location_id: 'market',
    previous_visit: { arrival_tick: '70000', departure_tick: '71000' },
    return_window: { departure_tick: '72000', arrival_tick: '72300' },
    since_return: [{ id: 'notice-id', title: '店门换了新锁。', description: '锁匠贴了值守时段。', observed_tick: '72200' }],
    scene_comparison: {
      as_of_tick: '71000', current_tick: '72300', comparison_scope: ['visible_people', 'visible_items'],
      previously_visible_people: [{ id: 'old-person-id', name: '先前在场的人' }],
      currently_visible_people: [{ id: 'clerk', name: '店员' }],
      newly_visible_people: [{ id: 'clerk', name: '店员' }],
      no_longer_visible_people: [{ id: 'old-person-id', name: '先前在场的人' }],
      previously_visible_items: [{ id: 'old-item-id', name: '旧告示架' }],
      currently_visible_items: [{ id: 'new-item-id', name: '蓝色木箱' }],
      newly_visible_items: [{ id: 'new-item-id', name: '蓝色木箱' }],
      no_longer_visible_items: [{ id: 'old-item-id', name: '旧告示架' }],
      evidence_ids: ['departure-event-id'],
    },
    continuing_matters: [{
      id: 'known-topic-id', kind: 'discovered_topic', title: '失物的去向', summary: '店员提到昨晚的清扫队。',
      updated_tick: '72300', evidence_ids: ['evidence-id'], people: [{ id: 'clerk', name: '店员', role: 'participant' }],
      followup: { mode: 'ask_gm', text: '根据我掌握的线索，清扫队把失物送去了哪里？' },
    }],
  }
  const html = render({ ...projection, scene_continuity: continuity }, { clockTick: 72300n })
  for (const text of ['记得与变化', '上次停留', '回来后仍能看到', '店门换了新锁。', '锁匠贴了值守时段。',
    '现场可见差异', '现在可见', '蓝色木箱', '上次离开前可见', '先前在场的人', '旧告示架',
    '仍在继续', '失物的去向', '店员', '询问这件事']) assert.ok(html.includes(text), text)
  assert.ok(!html.includes('known-topic-id'))
  assert.ok(!html.includes('evidence-id'))
  assert.ok(!html.includes('departure-event-id'))
  assert.deepEqual(sceneContinuityDraft(continuity.continuing_matters[0]), {
    mode: 'ask_gm',
    text: '根据我掌握的线索，清扫队把失物送去了哪里？',
    source: { kind: 'continuity', id: 'known-topic-id' },
  })
})

test('a follow-up card uses the returned thread summary and timestamp without inventing NPC actions', () => {
  const html = render({
    ...projection,
    scene_followups: [{
      id: 'followup-2', person_id: 'clerk', person_name: '店员',
      summary: '她仍在柜台旁整理旧账本。', source_label: '本地目击', tick: '72300',
      question: '账本里这笔红色记号是怎么回事？',
    }],
  })
  assert.match(html, /她仍在柜台旁整理旧账本。/)
  assert.match(html, /来源 · 本地目击/)
  assert.doesNotMatch(html, /账本里这笔红色记号是怎么回事？/)
  assert.doesNotMatch(html, /她替我.*|她决定.*|她主动.*|她会.*行动/)
})

test('long follow-ups are shortened and keep one unsent ask action', () => {
  const summary = '店员整理了柜台附近的账本，又回想起前几天来过的客人，补充了许多这次不需要在场景里展开的细节，也记下了柜台边的一点变化。'
  const question = '根据她提到的账本和客人，我追问那笔记录为什么会出现。'
  const html = render({ ...projection, scene_followups: [{
    id: 'long-followup', person_id: 'clerk', person_name: '店员', summary,
    source_label: '刚才的交谈', tick: '72300', question,
  }] })
  assert.ok(html.includes('准备追问'))
  assert.ok(html.includes(`${Array.from(summary).slice(0, 48).join('')}…`))
  assert.ok(!html.includes(summary))
  assert.ok(!html.includes(question))
})

test('scene status only shows the player’s relevant health, low needs and owned resources', () => {
  const state = {
    ...projection,
    entities: {
      ...projection.entities,
      player: {
        ...projection.entities.player,
        components: {
          inner_state: { mood: '心怀期待' },
          health: {
            current: 21,
            maximum: 24,
            injuries: [{ injury_id: 'injury-1', injury_type: 'sprain', severity: 2, treated: false, description: '脚踝扭伤' }],
            conditions: [],
          },
          needs: {
            food: { value: 12, desired: 80, critical_below: 20 },
            water: { value: 79, desired: 80, critical_below: 20 },
          },
        },
      },
    },
    resources: {
      personal: { resource_id: 'coin', balance: '18', owner_id: 'player' },
      other: { resource_id: 'private_gem', balance: '99', owner_id: 'clerk' },
    },
  }
  const html = render(state)
  for (const text of ['当前状态', '健康 21/24', '脚踝扭伤', '食物 · 12/100 · 已到临界值', 'coin · 18']) assert.ok(html.includes(text), text)
  assert.ok(!html.includes('饮水 · 79/100'))
  assert.ok(!html.includes('private_gem'))
})

test('unavailable projection suppresses every actionable entry', () => {
  const html = render(projection, { viewError: true })
  assert.match(html, /当前分支的场景暂时无法读取/)
  for (const text of ['市集', '建立私人案卷', '摊位打烊前询价', '找到失物', '车站',
    '心怀期待', '有些疲惫', '挚友', '地区变化', '河堤修缮', '旧桥坍塌']) assert.ok(!html.includes(text), text)
})

test('older projections have usable empty states, and projecting an existing case links to its journal', () => {
  const oldState = { ...projection, scene_opportunities: undefined, available_case_anchors: undefined, goals: [] }
  assert.match(render(oldState), /观察周围.*眼前没有已知的机会.*目前没有进行中的个人目标/s)
  const filed = render({ ...projection, case_files: [{ case_id: 'case' }] })
  assert.match(filed, /查看调查日志/)
  assert.doesNotMatch(filed, /建立私人案卷/)
})

test('travel shows the known destination and arrival without showing previous local actions', () => {
  const traveling = render({
    ...projection,
    scene_opportunities: [],
    own_active_travel: { status: 'in_transit', route_id: 'local', to_place_id: 'station', departed_tick: '72000', arrival_tick: '72600' },
  }, { clockTick: 72300n })
  assert.match(traveling, /前往车站.*世界历第 1 年第 2 日 00:10:00/s)
  assert.match(traveling, /已行进.*5 分钟.*10 分钟.*进度与暂停原因/s)
  assert.ok(!traveling.includes('河堤修缮'))
  assert.ok(!traveling.includes('旧桥坍塌'))
  assert.doesNotMatch(traveling, /店员|建立私人案卷|可走路线/)
})

test('delivered private letters show read and reply controls from the player projection', () => {
  const letter = {
    letter_id: 'letter-private-id',
    sender_id: 'clerk',
    sender_name: '店员',
    recipient_id: 'player',
    recipient_name: '行者',
    text: '底片已经洗好了。',
    sent_tick: '72000',
    delivery_status: 'delivered',
    can_read: true,
    can_reply: true,
  }
  const html = render({ ...projection, own_private_letters: [letter] })
  assert.match(html, /私人信件/)
  assert.match(html, /底片已经洗好了。/)
  assert.match(html, /阅读并标记已读/)
  assert.match(html, /写一段回信/)
  assert.match(html, /预览回信/)
  assert.doesNotMatch(html, /letter-private-id/)

  const pendingHtml = render({ ...projection, own_private_letters: [{
    ...letter, delivery_status: 'pending_delivery', can_read: false, can_reply: false,
  }] })
  assert.doesNotMatch(pendingHtml, /底片已经洗好了。/)
  const envelope = render({ ...projection, own_private_letters: [{
    ...letter, delivery_status: 'available_for_pickup', can_pickup: true, can_read: false, can_reply: false,
  }] })
  assert.match(envelope, /领取来信/)
  assert.doesNotMatch(envelope, /底片已经洗好了。|阅读并标记已读|预览回信/)
})

test('a present character shows public hours, the player’s own promises and dated known changes', () => {
  const html = render({
    ...projection,
    scene_npc_readback: {
      clerk: {
        public_schedule: [{ activity: 'work', place_name: '市集', start_second: 28_800, duration_seconds: 3_600, every_days: 2 }],
        known_changes: [{ claim: '班次已经调整。', received_tick: '72300' }],
      },
      distant: { public_schedule: [], known_changes: [{ claim: '远方消息', received_tick: '0' }] },
    },
    own_promises: [{ promise_id: 'promise', counterparty_id: 'clerk', status: 'active', text: '替店员找回钥匙' }],
  })
  assert.match(html, /通常的公开作息.*市集.*工作.*每 2 日 08:00 起.*持续 1 小时/s)
  assert.match(html, /与我的约定.*替店员找回钥匙.*我获知的近况.*<q>班次已经调整。<\/q>.*世界历第 1 年第 2 日 00:05:00/s)
  assert.doesNotMatch(html, /远方消息/)
})

test('player recap uses projected memories and excludes distant entity tags', () => {
  const copy = structuredClone(projection)
  copy.entities.market.components.open_state_tags = { tags: ['working'] }
  copy.entities.station.components.open_state_tags = { tags: ['unknown_remote'] }
  copy.knowledge.push({ id: 'receipt', summary: '我听见修好的钟再次报时。', received_tick: '72300' })
  const html = render(copy)
  assert.match(html, /working/)
  assert.match(html, /修好的钟/)
  assert.doesNotMatch(html, /unknown_remote/)
})

test('scene displays local active pulses, local rumors, and public reputation without leaking distant ones', () => {
  const copy = structuredClone(projection)
  copy.entities.market.components.macro_state.active_pulses = [
    { text: '梅雨让石板路潮湿起来，茶馆里挤满闲聊的街坊。', mood_hint: '慵懒怀旧' },
  ]
  copy.entities.market.components.macro_state.local_rumors = [
    { text: '北码头昨晚停了一艘挂蓝灯的怪船。', updated_tick: '72300' },
  ]
  copy.entities.station.components.macro_state.local_rumors = [
    { text: '不应显示的远方流言', updated_tick: '72300' },
  ]
  copy.entities.clerk.components.inner_state.public_reputation = ['修钟巧手']
  copy.entities.distant.components.inner_state.public_reputation = ['远方恶名']
  const html = render(copy)
  for (const text of ['当下脉动', '梅雨让石板路潮湿起来', '慵懒怀旧', '街头流言', '北码头昨晚停了一艘挂蓝灯的怪船', '口碑 · 修钟巧手']) {
    assert.ok(html.includes(text), `expected ${text}`)
  }
  assert.ok(!html.includes('不应显示的远方流言'))
  assert.ok(!html.includes('远方恶名'))
})

test('scene displays org stances, carried rumor provenance, atmosphere lead, and player unread notes', () => {
  const copy = structuredClone(projection)
  copy.entities.market.components.macro_state.active_pulses = [
    { text: '早市刚散，空气里飘着豆浆和煤烟味。' },
  ]
  copy.entities.market.components.macro_state.local_rumors = [
    { text: '北码头停了挂蓝灯的船。', updated_tick: '72300', carried_from_elsewhere: true },
  ]
  copy.entities.market.components.macro_state.org_stances = [
    { org_name: '老街互助会', summary: '贴出告示征集旧站牌目击者。', updated_tick: '72300' },
  ]
  copy.entities.player.components.inner_state.unread_notes = [
    { note_id: 'n1', sender_name: '邵文', text: '我先去修理棚核对门牌，晚上回来找你。', sent_tick: '72300' },
  ]
  const html = render(copy)
  for (const text of ['此刻印象', '本地组织动向', '老街互助会', '贴出告示征集旧站牌目击者', '外地传来', '留给你的字条与捎信', '邵文', '我先去修理棚核对门牌']) {
    assert.ok(html.includes(text), `expected ${text}`)
  }
})


test('public changes are shown as observations and offer a non-leading provenance question', () => {
  const state = { ...projection, scene_continuity: {
    location_id: 'market',
    scene_comparison: {
      as_of_tick: '72000', current_tick: '72300', comparison_scope: ['public_changes'],
      previously_visible_people: [], currently_visible_people: [], newly_visible_people: [], no_longer_visible_people: [],
      previously_visible_items: [], currently_visible_items: [], newly_visible_items: [], no_longer_visible_items: [],
      changes: [{ id: 'bridge-change', name: '桥边多了路牌', description: '新牌子指向山路。' }],
      evidence_ids: ['public-sign-record'],
    },
    continuing_matters: [{ id: 'bridge-change', kind: 'public_change', title: '桥边多了路牌', summary: '新牌子指向山路。' }],
  } }
  const html = render(state)
  assert.match(html, /现场可见差异/)
  assert.match(html, /公开变化 · 尚未判断原因/)
  assert.match(html, /桥边多了路牌/)
  assert.match(html, /询问来历/)
})

test('letter access is surfaced from the scene and the phone scene can expand or collapse', async () => {
  const letter = {
    letter_id: 'letter-1', sender_id: 'clerk', sender_name: '店员', recipient_id: 'player', recipient_name: '行者',
    text: '天黑前请来桥边见我。', sent_tick: '72100', delivery_status: 'delivered', can_read: true,
    can_reply: true, read_tick: null,
  }
  const html = render({ ...projection, own_private_letters: [letter] })
  assert.match(html, /来信与字条/)
  assert.match(html, /1 封来信待领取或阅读/)
  assert.match(html, /阅读并标记已读/)
  assert.match(html, /天黑前请来桥边见我。/)
  assert.match(html, /class="play-scene-mobile-expand" aria-expanded="false"/)
  const css = await readFile(new URL('./PlaySceneCard.css', import.meta.url), 'utf8')
  assert.match(css, /@media \(max-width: 760px\)/)
  assert.match(css, /\.play-scene-card\[data-mobile-expanded='false'\]/)
  assert.match(css, /\.play-scene-mobile-expand \{ display: none;/)
  assert.match(css, /\.play-scene-mobile-expand \{ display: inline-flex;/)
  assert.match(css, /background: var\(--scene-paper-dim\); border: 1px solid var\(--scene-paper-line\)/)
  assert.match(css, /\.play-scene-caption-row \{ display: flex; align-items: end; justify-content: space-between;/)
  assert.match(css, /\.scene-play \.play-scene-card \.play-scene-hero-caption h2 \{ text-shadow:/)
  assert.match(css, /\.app-shell\[data-theme\] \.play-scene-card\[data-mobile-expanded='false'\] \.play-scene-hero-caption h2 \{ font-size: clamp\(16px, 4.6cqw, 20px\)/)
  assert.match(css, /\.scene-play \.scene-story \.composer-wrap \{ position: sticky/)
  assert.match(css, /height: calc\(100svh - 220px\); min-height: 0/)
  assert.match(css, /align-items: stretch; flex: 1; gap: 8px; height: calc\(100svh - 220px\)/)
  assert.match(css, /\.scene-play \.scene-story \.conversation-blank \{ flex: 1 1 auto; min-height: 0;/)
  assert.match(css, /\.scene-play-grid > \.play-scene-card \{ width: 100%;/ )
  assert.match(css, /\.play-scene-card\[data-mobile-expanded='false'\] \.play-scene-stage \{ display: none;/)
  assert.match(css, /\.play-scene-card\[data-mobile-expanded='false'\] \.play-scene-context \{ display: none;/)
})


test('known English role tags are localized while custom titles and names stay intact', () => {
  const copy = structuredClone(projection)
  copy.entities.clerk.components.public_role = 'repair technician'
  copy.relations[0].label_display = 'close_friend'
  const html = render(copy)
  assert.match(html, /维修技师/)
  assert.match(html, /关系 · 挚友/)
  assert.doesNotMatch(html, /关系 · close_friend/)

  copy.entities.clerk.components.public_role = 'Alice’s late-night repair shop'
  const custom = render(copy)
  assert.match(custom, /Alice’s late-night repair shop/)
})

test('known occupation card titles are localized without rewriting custom job titles', () => {
  const html = renderToStaticMarkup(createElement(OccupationsPanel, {
    postings: [{ posting_id: 'p1', title: 'bus driver', revision: 1 }], assignments: [],
    projectionAvailable: true, loading: false, viewError: null, canPrepareAction: true, onPrepareAction() {},
  }))
  assert.match(html, /公交司机/)
  const custom = renderToStaticMarkup(createElement(OccupationsPanel, {
    postings: [{ posting_id: 'p2', title: 'Alice’s tea room keeper', revision: 1 }], assignments: [],
    projectionAvailable: true, loading: false, viewError: null, canPrepareAction: true, onPrepareAction() {},
  }))
  assert.match(custom, /Alice’s tea room keeper/)
})
