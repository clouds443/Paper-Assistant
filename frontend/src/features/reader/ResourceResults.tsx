import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import type { ResourceCandidate, ResourceCheck, ResourceResult, ResourceScope } from '../../api/externalResources'

const owners = {official:'官方资料', likely:'作者归属待核实', third_party:'第三方资料', uncertain:'归属待核验'}
const groups = [
  {title:'作者官方资料', classifications:['official']},
  {title:'第三方复现', classifications:['third_party']},
  {title:'归属待核实', classifications:['likely','uncertain']},
]
const kinds = {repository:'代码仓库', project_page:'项目主页', model:'模型', dataset:'数据集', community_report:'社区反馈'}
const sources = {paper:'论文原文', project_page:'项目主页', repository:'仓库说明', search:'搜索结果', community_report:'社区反馈', user_link:'用户提供的链接'}
const resources = {code:'代码', weights:'权重', data:'数据'}
const types = ['code','weights','data'] as const
const availability = {confirmed:'已确认公开', unreleased:'已声明暂未发布', unknown:'尚未确认'}
const timestamp = new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium',timeStyle:'medium'})
const diagnostics:Record<string,string> = {
  RATE_LIMITED:'来源限流', TIMEOUT:'来源响应超时', NEED_SETUP:'通道尚未配置', NOT_FOUND:'来源未找到',
  UPSTREAM_BROKEN:'来源暂不可用', PLATFORM_BLOCKED:'平台拒绝访问', NEED_LOGIN:'来源需要登录',
  BUSY:'通道繁忙', INVALID_RESPONSE:'来源响应无效', OUTPUT_LIMIT:'超过读取上限', BAD_INPUT:'来源地址无效',
  CANCELLED:'查找已取消',
}
function Timestamp({at}:{at:string}) {
  const date = new Date(at)
  return <time dateTime={at}>{Number.isNaN(date.getTime()) ? at : timestamp.format(date)}</time>
}
function criterion(value:string) {
  return Object.entries(diagnostics).find(([code])=>value.includes(code))?.[1] ?? value
}
function publicHref(url:string) {
  try {
    const parsed = new URL(url)
    return ['https:','http:'].includes(parsed.protocol) && !parsed.username && !parsed.password ? parsed.href : null
  } catch { return null }
}
function SourceLink({url,children}:{url:string;children:ReactNode}) {
  const href=publicHref(url)
  return href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>
}
function callLabel(check:ResourceCheck) {
  const channel=({web:'网页', github:'GitHub'} as Record<string,string>)[check.channel] ?? check.channel
  const action=({read:'读取',search:'检索'} as Record<string,string>)[check.action] ?? check.action
  return channel+' · '+action
}
export function ResourceChecks({checks,active}:{checks:ResourceCheck[];active:boolean}) {
  if (!checks.length) return null
  const last=checks[checks.length-1]
  return <div className="resource-checks">
    {active && <p aria-live="polite">{last.status==='running'?'正在核查':'最近调用'} · {callLabel(last)} · {last.target}</p>}
    <details><summary>来源核查记录（已结束 {checks.filter(check=>!['running','started'].includes(check.status)).length} 次）</summary>
      <ol>{checks.map((check,i)=><li key={i}><strong>{callLabel(check)}</strong>
        {' · '}{check.code ? criterion(check.code) : ({ok:'已完成',error:'失败',cancelled:'已取消',running:'进行中',started:'进行中'} as Record<string,string>)[check.status] ?? check.status}
        <div>{check.target}</div><small><Timestamp at={check.at}/>{typeof check.elapsed_ms==='number' && ' · '+check.elapsed_ms+' ms'}</small>
      </li>)}</ol>
    </details>
  </div>
}
function ResourceCard({candidate,scope}:{candidate:ResourceCandidate;scope:ResourceScope}) {
  return <article className="resource-card" aria-label={candidate.title}>
    <div className="resource-card__meta"><span>{kinds[candidate.kind] ?? candidate.kind}</span>
      <strong data-classification={candidate.classification}>{owners[candidate.classification] ?? '归属待核验'}</strong>
    </div>
    <h3><SourceLink url={candidate.url}>{candidate.title || candidate.url}</SourceLink></h3>
    <small>{candidate.url}</small>
    {candidate.license && <small>仓库许可证 · {candidate.license}</small>}
    {candidate.revision && <small>来源版本 · {candidate.revision}</small>}
    <p>{candidate.reason}</p>
    {candidate.start_url && <SourceLink url={candidate.start_url}>从 README 开始复现</SourceLink>}
    <dl className="resource-availability">{types.map(type=><div key={type}>
      <dt>{resources[type]}</dt><dd>{availability[candidate.availability[type]] ?? availability.unknown}</dd>
    </div>)}</dl>
    <h4>核验依据</h4>
    {candidate.evidence.length===0 && <p>本次没有取得可定位的来源证据。</p>}
    <ul className="resource-evidence">{candidate.evidence.map((e,i)=><li key={i}>
      {e.source==='paper' && e.page!=null && Number.isInteger(e.page) && e.page>0 ?
        <><Link to={'/papers/'+encodeURIComponent(scope.paper)+'?'+new URLSearchParams({version:scope.version,page:String(e.page)})}
          state={{resourceQuote:e.quote}}>
          论文第 {e.page} 页</Link>{' · '}<SourceLink url={e.url}>论文所列链接</SourceLink></> :
        <SourceLink url={e.url}>{sources[e.source] ?? e.source}</SourceLink>}
      {e.quote && <blockquote>{e.quote}</blockquote>}
      {e.resource && e.resource_url && <SourceLink url={e.resource_url}>{resources[e.resource]}地址</SourceLink>}
      <small>核查于 <Timestamp at={e.checked_at}/></small>
    </li>)}</ul>
    <small>资料核查于 <Timestamp at={candidate.checked_at}/></small>
  </article>
}
export function ResourceResults({result,scope}:{result:ResourceResult;scope:ResourceScope}) {
  return <>
    <div className="resource-outcome">
      <h3>{result.verdict==='not_found'
        ? result.status==='completed' ? '本次未找到可核验的公开资料' : '已核查的来源中尚未找到可核验资料'
        : owners[result.verdict] ?? '归属待核验'}</h3>
      <p>作者资源 · {types.map(type=>resources[type]+'：'+(availability[result.availability[type]] ?? availability.unknown)).join(' · ')}</p>
      <small>核查于 <Timestamp at={result.checked_at}/></small>
    </div>
    {result.warnings.length>0 && <ul className="resource-warnings" aria-label="核查限制">
      {result.warnings.map((message,i)=><li key={i}>{criterion(message)}{criterion(message)!==message && <small>（{message}）</small>}</li>)}
    </ul>}
    {groups.map(group=>{
      const cards=result.candidates.filter(item=>group.classifications.includes(item.classification))
      return cards.length>0 && <section key={group.title} className="resource-group" aria-label={group.title}>
        <h3>{group.title}（{cards.length}）</h3>
        {cards.map(item=><ResourceCard key={item.url} candidate={item} scope={scope}/>)}
      </section>
    })}
  </>
}
