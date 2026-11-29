import { expect, it } from 'vitest'
import { correspondingY, paragraphLandmarks } from '../src/features/reader/linkedScroll'
import type { AlignmentAnchor } from '../src/features/reader/translationArtifacts'

function anchor(sourceTop:number, sourceBottom:number, targetTop:number, targetBottom:number): AlignmentAnchor {
  return {block_id:'block', source_page_index:2, translated_page_index:3,
    source_bbox:{x0:0,x1:100,y0:sourceTop,y1:sourceBottom},
    translated_bbox:{x0:0,x1:100,y0:targetTop,y1:targetBottom}}
}

it('links both scroll directions within a paragraph and between neighboring paragraphs on the displayed pair', () => {
  const first = anchor(20,60,40,100), second = anchor(80,100,120,150)
  const points = paragraphLandmarks([first,second,{...first, role:'formula'},
    {...second, translated_page_index:4}, {...first, role:'publication_note'}], 2, 3)
  expect(points).toHaveLength(4)
  expect(correspondingY(points,'source',40)).toBe(70)
  expect(correspondingY(points,'target',70)).toBe(40)
  expect(correspondingY(points,'source',70)).toBe(110)
  expect(correspondingY(points,'target',110)).toBe(70)
  expect(correspondingY(paragraphLandmarks([first],2,4),'source',40)).toBeUndefined()
})
