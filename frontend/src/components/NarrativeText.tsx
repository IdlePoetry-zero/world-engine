import { Fragment } from 'react'

function inline(text: string) {
  return text.split(/(\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g).map((part, i) => {
    if (part.length > 4 && part.startsWith('**') && part.endsWith('**')) return <strong key={i}>{part.slice(2,-2)}</strong>
    if (part.length > 2 && part.startsWith('*') && part.endsWith('*')) return <em key={i}>{part.slice(1,-1)}</em>
    return <Fragment key={i}>{part}</Fragment>
  })
}

/** Narrative formatting only; raw HTML, links and remote embeds remain inert text. */
export function NarrativeText({ text }: { text: string }) {
  const blocks = []
  let paragraph: string[] = []
  let list: string[] = []
  function flush() {
    if (paragraph.length) blocks.push(<p key={blocks.length}>{inline(paragraph.join('\n'))}</p>)
    if (list.length) blocks.push(<ul key={blocks.length}>{list.map((s,i)=><li key={i}>{inline(s)}</li>)}</ul>)
    paragraph = []
    list = []
  }
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) flush()
    else if (/^>\s?/.test(line)) { flush(); blocks.push(<blockquote key={blocks.length}>{inline(line.replace(/^>\s?/,''))}</blockquote>) }
    else if (/^[-*] /.test(line)) { if (paragraph.length) flush(); list.push(line.slice(2)) }
    else { if (list.length) flush(); paragraph.push(line) }
  }
  flush()
  return <div className="narrative-text">{blocks}</div>
}
