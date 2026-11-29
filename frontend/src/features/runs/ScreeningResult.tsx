import { EvidenceCitations } from '../../components/EvidenceLink/EvidenceCitations'

const verdicts: Record<string, string> = {
  prioritize: '优先阅读', background: '作为背景阅读', deprioritize: '降低阅读优先级', insufficient_information: '信息不足',
}
const criteria: Record<string, string> = {
  topic_relevance: '主题相关性', problem_clarity: '问题表述', experimental_support: '实验证据',
  reproducibility: '可复现性', sections_worth_reading: '建议阅读的章节', obvious_gaps: '证据缺口',
}
const ratings: Record<string, string> = {
  high: '高', medium: '中', low: '低', insufficient_information: '信息不足',
}
type Dimension = { name: string; rating: string; reason: string; evidence_ids?: string[] }
export type ScreeningReport = {
  paper_id: string; verdict: string; summary: string; research_topic?: string; dimensions?: Dimension[]
}

export function ScreeningResult({ report, projectId }: { report: ScreeningReport; projectId: string }) {
  return <section className="reading-report" aria-label="论文筛选结果">
    <h3>{verdicts[report.verdict] ?? '筛选结果'}</h3>
    {report.research_topic && <p>筛选主题 · {report.research_topic}</p>}
    <p>{report.summary}</p>
    <div className="reading-report__grid">
      {(report.dimensions ?? []).map(item => {
        const name = criteria[item.name] ?? item.name
        return <article key={item.name} className="reading-finding">
          <h4>{name} · {ratings[item.rating] ?? item.rating}</h4>
          <p>{item.reason}</p>
          <EvidenceCitations evidenceIds={item.evidence_ids} projectId={projectId} label={name+'的原文依据'}/>
        </article>
      })}
    </div>
  </section>
}
