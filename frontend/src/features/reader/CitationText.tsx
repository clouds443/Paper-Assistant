import type { ReactNode } from 'react'
import type { Mention } from '../../api/citations'
export function CitationText({text,blockId,mentions,highlight,onOpen}:{text:string,blockId:string,mentions:Mention[],highlight?:{start:number,end:number}|null,onOpen:(mention:Mention)=>void}) {
 const chars=Array.from(text), segments:ReactNode[]=[]
 const spans=mentions.flatMap(m=>m.source_spans.filter(s=>s.block_id===blockId).map(s=>({m,...s}))).sort((a,b)=>a.start_char-b.start_char)
 const marked=(start:number,end:number)=>{const cuts=[start,end,...(highlight?[highlight.start,highlight.end].filter(n=>n>start&&n<end):[])].sort((a,b)=>a-b);return cuts.slice(0,-1).map((n,i)=>highlight&&n>=highlight.start&&n<highlight.end?<mark key={n}>{chars.slice(n,cuts[i+1]).join('')}</mark>:chars.slice(n,cuts[i+1]).join(''))}
 let cursor=0
 for(const span of spans){if(span.start_char<cursor||span.end_char>chars.length)continue;segments.push(...marked(cursor,span.start_char));segments.push(<button className="citation-text" type="button" key={span.m.id+span.start_char} onClick={()=>onOpen(span.m)}>{marked(span.start_char,span.end_char)}</button>);cursor=span.end_char}
 segments.push(...marked(cursor,chars.length));return <>{segments}</>
}
