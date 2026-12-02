import { useState } from 'react'
import type { WorldPackAuthoringDraft, WorldState } from '../api/client'

import { composeOpening, type Place, type Actor, type Route, type ClockDraft, type OpeningRelation, type SourceCard, type SourceBook, type RouteConstraints, type OpeningConstraint } from './composeOpening'

const categories = { economy: '经济', order_and_security: '秩序与安全', faction_power: '势力', culture_and_ideology: '文化', ecology_and_anomaly: '生态与异常', infrastructure: '基础设施' }

export function WorldPackComposer({ state, onApply, busy }: { state?: WorldState; onApply: (draft: WorldPackAuthoringDraft) => void; busy: boolean }) {
  const [title, setTitle] = useState('我的世界')
  const [packId, setPackId] = useState(() => `world-${crypto.randomUUID()}`)
  const [places, setPlaces] = useState<Place[]>([{ id: 'place-1', name: '起始地点' }])
  const [actors, setActors] = useState<Actor[]>([{ id: 'actor-1', name: '旅人', place: 'place-1', pursuit: '' }])
  const [routes, setRoutes] = useState<Route[]>([])
  const [clock, setClock] = useState<ClockDraft>({ title: '', consequence: '', segments: 6 })
  const [player, setPlayer] = useState('actor-1')
  const [relations, setRelations] = useState<OpeningRelation[]>([])
  const [cards, setCards] = useState<SourceCard[]>([])
  const [book, setBook] = useState<SourceBook>()
  const [constraints, setConstraints] = useState<OpeningConstraint[]>([])
  const [error, setError] = useState('')
  async function readSource(file: File | undefined, kind: 'card' | 'book') {
    if (!file) return
    try {
      const source: unknown = JSON.parse(await file.text())
      if (!source || typeof source !== 'object' || Array.isArray(source)) throw new Error('请选择 JSON 对象文件。')
      if (kind === 'book') setBook({ source, fileName: file.name, visibility: 'author_only' })
      else setCards(current => [...current, { alias: 'card-' + crypto.randomUUID(), location: places[0].id, fileName: file.name, card: source }])
      setError('')
    } catch { setError('文件无法作为 JSON 对象读取，请检查格式。') }
  }
  const [step, setStep] = useState(0)
  function importSetting() {
    if (!state?.player_id) return
    const entities = Object.values(state.entities).filter(e => e.status === 'active' && !e.components?.hidden)
    const locations = entities.filter(e => ['place', 'location'].includes(e.kind))
    const ids = new Map(locations.map(e => [e.id, 'p-' + e.id]))
    const people = entities.filter(e => ['person', 'character'].includes(e.kind) && ids.has(e.location_id ?? ''))
    if (!people.some(e => e.id === state.player_id)) {
      setError('当前玩家尚无可提取的开局地点，请在地图页手动添加。')
      return
    }
    setPlaces(locations.map(e => ({ id: ids.get(e.id)!, name: e.name || '地点' })))
    setActors(people.map(e => ({ id: 'a-' + e.id, name: e.name || '人物', place: ids.get(e.location_id!)!, pursuit: '' })))
    const links: Route[] = []
    for (const e of locations) {
      const place = e.components?.place as { routes?: ({ to_place_id: string; travel_ticks: number | string } & RouteConstraints)[] } | undefined
      for (const route of place?.routes ?? []) {
        const to = ids.get(route.to_place_id), ticks = Number(route.travel_ticks)
        if (to && Number.isSafeInteger(ticks) && ticks > 0) links.push({
          from: ids.get(e.id)!, to, hours: ticks / 3600,
          constraints: { capacity: route.capacity, risk: route.risk, is_open: route.is_open,
            access_tags: route.access_tags, travel_modes: route.travel_modes },
        })
      }
    }
    setRelations([])
    setCards([])
    setBook(undefined)
    setRoutes(links)
    setPlayer('a-' + state.player_id)
    setError('')
  }
  const options = places.map(p => <option key={p.id} value={p.id}>{p.name}</option>)
  const valid = title.trim() && /^[A-Za-z][A-Za-z0-9_.-]{0,119}$/.test(packId) && places.every(p=>p.name.trim()) && actors.every(a=>a.name.trim())
    && (!clock.title.trim() || (clock.consequence.trim() && Number.isInteger(clock.segments) && clock.segments >= 4 && clock.segments <= 12))
    && relations.every(r => r.from !== r.to && r.label.trim() && Number.isInteger(r.trust) && Math.abs(r.trust) <= 100)
    && routes.every(r=>r.from !== r.to && Number.isSafeInteger(Math.round(r.hours * 3600)) && Math.round(r.hours * 3600) > 0)
  return <fieldset disabled={busy}><legend>可视化开局</legend>
    <div>{['基本设定','地图与路线','人物与追求'].map((label, i) => <button type="button" className="text-button" key={label} aria-pressed={step === i} onClick={()=>setStep(i)}>{label}</button>)}</div>
    {step === 0 && <>
      <label>世界名<input value={title} onChange={e=>setTitle(e.target.value)} /></label>
      <label>包标识<input value={packId} onChange={e=>setPackId(e.target.value)} /></label>
      <details><summary>地区进程钟（可选）</summary>
        <label>公开议题<input maxLength={120} value={clock.title} onChange={e=>setClock({...clock,title:e.target.value})}/></label>
        <label>议题类别<select value={clock.category ?? 'culture_and_ideology'} onChange={e => setClock({...clock, category:e.target.value})}>
          {Object.entries(categories).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></label>
        <label>进程走满时的后果<input maxLength={320} value={clock.consequence} onChange={e=>setClock({...clock,consequence:e.target.value})}/></label>
        <label>总格数<input type="number" min={4} max={12} value={clock.segments} onChange={e=>setClock({...clock,segments:Number(e.target.value)})}/></label>
      </details>
      <details><summary>世界铁律（可选）</summary>
        {constraints.map((rule, i) => {
          const update = (patch: Partial<OpeningConstraint>) => setConstraints(rows => rows.map((value,j) => i === j ? {...value, ...patch} : value))
          return <fieldset key={i}><legend>设定规则 {i+1}</legend>
            <label>规则内容<input maxLength={240} value={rule.text} onChange={e=>update({text:e.target.value})}/></label>
            <label>适用对象<select value={rule.target_entity_id ?? rule.target_tier ?? 'global'} onChange={e=>{
              const value=e.target.value
              if(value==='global') update({scope:'global',target_tier:undefined,target_entity_id:undefined})
              else if(value==='core'||value==='supporting'||value==='background') update({scope:'tier',target_tier:value,target_entity_id:undefined})
              else update({scope:'entity',target_entity_id:value,target_tier:undefined})
            }}><option value="global">整个世界</option><option value="core">核心人物</option><option value="supporting">配角</option><option value="background">背景人物</option>
              {actors.map(actor=><option key={actor.id} value={actor.id}>{actor.name}</option>)}</select></label>
            {([['no_death','保护常规冲突中的生命'],['no_romance','禁止建立恋爱关系'],['no_departure','禁止主动离开所在地']] as const).map(([guard,label])=>
              <label key={guard}><input type="checkbox" checked={rule.hard_guards?.includes(guard) ?? false} onChange={e=>update({
                hard_guards:e.target.checked?[...(rule.hard_guards??[]),guard]:(rule.hard_guards??[]).filter(item=>item!==guard)
              })}/>{label}</label>)}
            <button type="button" onClick={()=>setConstraints(rows=>rows.filter((_,j)=>i!==j))}>移除规则</button>
          </fieldset>
        })}
        <button type="button" onClick={()=>setConstraints(rows=>[...rows,{text:'',scope:'global'}])}>添加世界铁律</button>
      </details>
      {state?.player_id && <details><summary>从当前分支提取开局</summary><p>使用活跃且未隐藏的人物、地点、位置和路线。导出前可在源文档复核，交易、私聊与账本留在原存档。</p><button type="button" onClick={importSetting}>将这些设定载入表单</button></details>}
    </>}
    {step === 1 && <>
      {places.map((p,i)=><label key={p.id}>地点名称<input value={p.name} onChange={e=>setPlaces(places.map((v,j)=>i===j?{...v,name:e.target.value}:v))}/></label>)}
      <button type="button" onClick={()=>setPlaces([...places,{id:'p-'+crypto.randomUUID(),name:'新地点'}])}>添加地点</button>
      {routes.map((r,i)=><div key={i}><label>出发地<select value={r.from} onChange={e=>setRoutes(routes.map((v,j)=>i===j?{...v,from:e.target.value}:v))}>{options}</select></label><label>目的地<select value={r.to} onChange={e=>setRoutes(routes.map((v,j)=>i===j?{...v,to:e.target.value}:v))}>{options}</select></label><label>路程（小时）<input type="number" step="any" value={r.hours} onChange={e=>setRoutes(routes.map((v,j)=>i===j?{...v,hours:Number(e.target.value)}:v))}/></label><button type="button" onClick={()=>setRoutes(routes.filter((_,j)=>j!==i))}>移除路线</button></div>)}
      <button type="button" disabled={places.length<2} onClick={()=>setRoutes([...routes,{from:places[0].id,to:places[1].id,hours:1}])}>添加单向路线</button>
    </>}
    {step === 2 && <>
      {actors.map((a,i)=><div key={a.id}><label>人物姓名<input value={a.name} onChange={e=>setActors(actors.map((v,j)=>i===j?{...v,name:e.target.value}:v))}/></label><label>开局地点<select value={a.place} onChange={e=>setActors(actors.map((v,j)=>i===j?{...v,place:e.target.value}:v))}>{options}</select></label><label>模拟关注度<select value={a.tier ?? 'background'} onChange={e=>setActors(actors.map((v,j)=>i===j?{...v,tier:e.target.value as Actor['tier']}:v))}><option value="core">核心人物</option><option value="supporting">配角</option><option value="background">背景人物</option></select></label><label>长期追求<input maxLength={240} value={a.pursuit} onChange={e=>setActors(actors.map((v,j)=>i===j?{...v,pursuit:e.target.value}:v))}/></label></div>)}
      <button type="button" onClick={()=>setActors([...actors,{id:'a-'+crypto.randomUUID(),name:'新人物',place:places[0].id,pursuit:''}])}>添加人物</button>
      {relations.map((r,i) => {
        const update = (patch: Partial<OpeningRelation>) => setRelations(values => values.map((v,j) => i === j ? {...v,...patch} : v))
        const people = actors.map(a => <option key={a.id} value={a.id}>{a.name}</option>)
        return <fieldset key={r.id}><legend>初始关系（仅双方知情）</legend>
          <label>从<select value={r.from} onChange={e=>update({from:e.target.value})}>{people}</select></label>
          <label>指向<select value={r.to} onChange={e=>update({to:e.target.value})}>{people}</select></label>
          <label>关系称呼<input value={r.label} maxLength={240} onChange={e=>update({label:e.target.value})}/></label>
          <label>初始信任<input type="number" min={-100} max={100} value={r.trust} onChange={e=>update({trust:Number(e.target.value)})}/></label>
          <button type="button" onClick={()=>setRelations(values=>values.filter(v=>v.id!==r.id))}>移除关系</button>
        </fieldset>
      })}
      <button type="button" disabled={actors.length<2} onClick={()=>setRelations([...relations,{id:crypto.randomUUID(),from:actors[0].id,to:actors[1].id,label:'相识',trust:0}])}>添加有向关系</button>
      <label>导入角色卡 JSON<input type="file" accept=".json" onChange={e=>void readSource(e.target.files?.[0],'card')}/></label>
      {cards.map(c=><label key={c.alias}>{c.fileName} 开局地点<select value={c.location} onChange={e=>setCards(cards.map(v=>v.alias===c.alias?{...v,location:e.target.value}:v))}>{options}</select><button type="button" onClick={()=>setCards(cards.filter(v=>v.alias!==c.alias))}>移除角色卡</button></label>)}
      <label>导入世界书 JSON<input type="file" accept=".json" onChange={e=>void readSource(e.target.files?.[0],'book')}/></label>
      {book && <label>{book.fileName} 可见范围<select value={book.visibility} onChange={e=>setBook({...book,visibility:e.target.value==='public'?'public':'author_only'})}><option value="author_only">仅作者</option><option value="public">公开</option></select><button type="button" onClick={()=>setBook(undefined)}>移除世界书</button></label>}
      <label>玩家角色<select value={player} onChange={e=>setPlayer(e.target.value)}>{actors.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
    </>}
    {error && <p role="alert">{error}</p>}
    <button type="button" disabled={!valid} onClick={()=>onApply(composeOpening(title,places,actors,routes,player,packId,clock,relations,cards,book,constraints))}>用表单生成待验证的世界包</button>
  </fieldset>
}
