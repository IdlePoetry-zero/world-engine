// Render the actual play component against an actor-projected synthetic acceptance save.
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const root = fileURLToPath(new URL('..', import.meta.url))
const server = await createServer({root, configFile: false, appType: 'custom', server: {middlewareMode: true, ws: false}})
try {
  const { PlaySceneCard } = await server.ssrLoadModule('/src/components/PlaySceneCard.tsx')
  const html = renderToStaticMarkup(createElement(PlaySceneCard, {state, loading: false, viewError: false, canPrepareAction: true, onPrepareAction() {}}))
  const player = state.entities[state.player_id]
  const place = state.entities[player.location_id]
  const stances = place?.components?.macro_state?.org_stances ?? []
  const notes = player.components?.inner_state?.unread_notes ?? []
  const letters = state.own_private_letters ?? []
  const escaped = value => renderToStaticMarkup(createElement('span', null, value)).slice(6, -7)
  const result = {
    projectedStances: stances.length,
    renderedStances: stances.filter(s => html.includes(escaped(s.org_name)) && html.includes(escaped(s.summary))).length,
    projectedNotes: notes.length,
    renderedNotes: notes.filter(n => html.includes(escaped(n.text))).length,
    projectedLetters: letters.length,
    renderedLetters: letters.filter(n => html.includes(escaped(n.text))).length,
    openingLead: html.includes('此刻印象'),
  }
  console.log(JSON.stringify(result))
  if (result.renderedStances < Math.min(3, stances.length) || result.renderedNotes < Math.min(3, notes.length) ||
      result.renderedLetters < letters.length || (stances.length && !result.openingLead)) process.exitCode = 1
} finally {
  await server.close()
}
