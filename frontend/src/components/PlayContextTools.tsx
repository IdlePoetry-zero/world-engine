import type { ReactNode, RefObject } from 'react'
import { Icon } from './Icon'

export function PlayContextTools({ elementRef, summary, children }: {
  elementRef: RefObject<HTMLDetailsElement | null>
  summary: string
  children: ReactNode
}) {
  return <details id="play-journey-tools" className="scene-tools" ref={elementRef}>
    <summary><Icon name="layers" size={18} /><strong>资料与旅程工具</strong><small>{summary}</small><Icon name="chevron" size={15} /></summary>
    <div className="scene-tools-content">{children}</div>
  </details>
}
