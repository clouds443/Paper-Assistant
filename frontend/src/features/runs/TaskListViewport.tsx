import { Component, createRef, type ReactNode } from 'react'
import type { TaskWindow } from './useTaskCenter'

type Props = { result?:TaskWindow; children:ReactNode }
type Anchor = { id:string; top:number }

// Snapshot the committed list immediately before React changes the DOM. Reading
// at request start would restore an old position if the user scrolled in flight.
export class TaskListViewport extends Component<Props, object, Anchor[] | null> {
  private list = createRef<HTMLDivElement>()

  getSnapshotBeforeUpdate(previous:Props):Anchor[] | null {
    const list = this.list.current
    if (!previous.result || previous.result === this.props.result || !list ||
        window.scrollY === 0 || list.getBoundingClientRect().top > 0) return null
    const visible:Anchor[] = []
    for (const card of list.querySelectorAll<HTMLElement>('[data-task-group]')) {
      const rect = card.getBoundingClientRect()
      if (rect.top >= window.innerHeight) break
      if (rect.bottom <= 0) continue
      const anchor = {id:card.dataset.taskGroup!, top:rect.top}
      if (card.contains(document.activeElement)) visible.unshift(anchor)
      else visible.push(anchor)
    }
    return visible
  }

  componentDidUpdate(_previous:Props, _state:object, visible:Anchor[] | null) {
    if (!visible?.length || !this.list.current) return
    const cards = new Map(Array.from(this.list.current.querySelectorAll<HTMLElement>('[data-task-group]'),
      card => [card.dataset.taskGroup, card]))
    for (const anchor of visible) {
      const card = cards.get(anchor.id)
      if (!card) continue
      const delta = card.getBoundingClientRect().top - anchor.top
      if (Math.abs(delta) >= 1) window.scrollBy(0, delta)
      break
    }
  }

  render() { return <div ref={this.list}>{this.props.children}</div> }
}
