import type { Mention } from '../../api/citations'

export function citationButtonAt(stage: HTMLElement, x: number, y: number): HTMLButtonElement | null {
 let hit: HTMLButtonElement | null = null
 let smallest = Infinity
 for (const rect of stage.querySelectorAll<HTMLElement>('[data-citation-rect]')) {
  const box = rect.getBoundingClientRect()
  const area = box.width * box.height
  if (area > 0 && area < smallest && x >= box.left && x <= box.right && y >= box.top && y <= box.bottom) {
   hit = rect.closest('button')
   smallest = area
  }
 }
 return hit
}

export function CitationOverlay({mentions,pageIndex,width,height,onOpen,activeId,hoveredId}:{mentions:Mention[],pageIndex:number,width:number,height:number,onOpen:(mention:Mention)=>void,activeId?:string|null,hoveredId?:string|null}) {
 return <div className="citation-overlay">{mentions.map(mention=>{
 const geometry=mention.page_rects?.find(g=>g.page_index===pageIndex && (g.rects??[]).length>0)
 if(!geometry)return <span key={mention.id} className="citation-degraded">引用坐标不可用，请使用结构化原文</span>
 const sx=width/(geometry.coordinate_space==='normalized_top_left'?1:geometry.width),sy=height/(geometry.coordinate_space==='normalized_top_left'?1:geometry.height)
 return <button key={mention.id} type="button" className="citation-overlay__mention" data-mention-id={mention.id}
  data-hovered={hoveredId === mention.id || undefined} aria-expanded={activeId === mention.id}
  aria-label={`查看引用 ${mention.marker_text}`} onClick={()=>onOpen(mention)}>{(geometry.rects??[]).map((r,i)=><span key={i} data-citation-rect className="citation-overlay__rect" style={{left:r.x0*sx,top:r.y0*sy,width:(r.x1-r.x0)*sx,height:(r.y1-r.y0)*sy}}/>)}</button>
 })}</div>
}
