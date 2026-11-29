import type { AlignmentAnchor } from './translationArtifacts'

export type ScrollPoint = { y: number; fraction: number }
export type ScrollReceiver = (position: ScrollPoint) => void
// Track the same reading line in both viewports. Varying this with scroll
// progress makes a shorter translated paragraph move backwards on small screens.
export const readingLine = 0.5

/** PDF coordinates on the two *visible* pages. Formula runs and marginal
 * notes can be out of reading order, so only prose contributes landmarks. */
export function paragraphLandmarks(anchors: AlignmentAnchor[], source: number, target?: number) {
  const points = anchors.filter(a => a.source_page_index === source && a.translated_page_index === target &&
    (!a.role || a.role === 'text')).flatMap(a => [
    { source: a.source_bbox.y0, target: a.translated_bbox.y0 },
    { source: a.source_bbox.y1, target: a.translated_bbox.y1 },
  ]).sort((a,b) => a.source - b.source || a.target - b.target)
  const landmarks: typeof points = []
  for (const point of points) {
    const last = landmarks.at(-1)
    if (!last || (point.source > last.source && point.target > last.target)) landmarks.push(point)
  }
  return landmarks
}

export function correspondingY(points: ReturnType<typeof paragraphLandmarks>, side: 'source'|'target', y: number) {
  if (!points.length) return undefined
  const other = side === 'source' ? 'target' : 'source'
  const i = points.findIndex(point => point[side] >= y)
  if (i <= 0) {
    const edge = points[i === 0 ? 0 : points.length - 1]
    return edge[other] + y - edge[side]
  }
  const before = points[i - 1], after = points[i]
  return before[other] + (after[other] - before[other]) * (y - before[side]) / (after[side] - before[side])
}
