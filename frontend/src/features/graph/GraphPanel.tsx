import { useProjectResource } from '../../app/useProjectResource'
import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'

import { getGraph, getRunGraph, nodeLabel, nodesByType, ENTITY_LABELS, RELATION_LABELS, GRAPH_STATUS, type KnowledgeGraph } from '../../api/graph'
import { DeliveryComposer, useDelivery } from '../research/DeliveryComposer'
import '../research/delivery.css'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { EvidenceCitations } from '../../components/EvidenceLink/EvidenceCitations'
import { useEvidence } from '../../components/EvidenceLink/EvidenceProvider'

/** Display only validated graph data; generation uses the shared explicit task composer. */
export function GraphPanel({ projectId }: { projectId: string }) {
  return <GraphProjectPanel key={projectId} projectId={projectId} />
}

function GraphProjectPanel({ projectId }: { projectId: string }) {
  const delivery = useDelivery(projectId)
  const [query] = useSearchParams()
  const run = query.get('run'), step = query.get('step'), attempt = Number(query.get('attempt')), ref = query.get('result')
  const [entityType, setEntityType] = useState(''), [relationType, setRelationType] = useState(''), [paperFilter, setPaperFilter] = useState('')
  const { close } = useEvidence()
  useEffect(() => () => close(), [close])
  const read = useCallback(async (signal: AbortSignal) => {
    if (!run && !step && !ref) return getGraph(projectId, signal)
    if (!run || !step || !ref || !Number.isInteger(attempt) || attempt < 1) throw new Error('固定图谱身份不完整')
    const snapshot = await getRunGraph(projectId, run, step, attempt, ref, signal)
    if (snapshot.project_id !== projectId || snapshot.run_id !== run || snapshot.step_id !== step || snapshot.attempt !== attempt || snapshot.result_ref !== ref || snapshot.graph.project_id !== projectId) throw new Error('固定图谱身份不匹配')
    return snapshot.graph
  }, [projectId, run, step, attempt, ref])
  const { data: graph, error: loadError, missing, loading, load } = useProjectResource<KnowledgeGraph>(read)
  const error = loadError

  return (
    <section className="panel delivery-panel">
      <DeliveryComposer projectId={projectId} kind="graph" delivery={delivery} />
      <h2>图谱快照</h2>
      <p className="hint">{run ? '当前为固定历史图谱；不会替换为项目最新结果。' : '当前项目图谱快照；历史任务请从任务结果打开固定快照。'}</p>
      {run && <details className="tech-details"><summary>固定图谱技术详情</summary><p>任务 {run} · 步骤 {step} · 第 {attempt} 次尝试 · 结果 {ref}</p></details>}
      {loading ? <p className="hint" role="status">正在加载图谱…</p> : null}
      {missing ? (
        <p className="hint">
          {run ? '此历史图谱快照不可用；不能使用当前项目图谱代替。' : '这个项目还没有图谱。选择论文后明确提交生成任务。'}
        </p>
      ) : null}
      {error ? (
        <ErrorPanel
          error={error}
          title="读取图谱失败"
          onRetry={() => void load()}
        />
      ) : null}

      {graph ? (
        <>
          <p className="muted">
            {(graph.nodes ?? []).length} 个实体 · {(graph.edges ?? []).length} 条关系
            {graph.truncated ? ' · 结果已截断，当前仅显示部分内容' : ''}
          </p>
          <p className="hint">计数表示此次验证保留的实体与关系，不代表全文覆盖。待核对内容仍是提议，需研究者验证。</p>
          <div className="row">
            <label>实体类型<select className="input" value={entityType} onChange={event => setEntityType(event.target.value)}><option value="">全部实体</option>{nodesByType(graph).map(([type]) => <option key={type} value={type}>{ENTITY_LABELS[type] ?? type}</option>)}</select></label>
            <label>关系类型<select className="input" value={relationType} onChange={event => setRelationType(event.target.value)}><option value="">全部关系</option>{[...new Set((graph.edges ?? []).map(edge => edge.type))].map(type => <option key={type} value={type}>{RELATION_LABELS[type] ?? type}</option>)}</select></label>
            <label>论文筛选<input className="input" value={paperFilter} onChange={event => setPaperFilter(event.target.value)} placeholder="论文 ID" /></label>
          </div>
          <ul className="list">
            {nodesByType(graph).map(([type, count]) => (
              <li key={type}>
                <span className="badge">{ENTITY_LABELS[type] ?? type}</span>
                <span>{count}</span>
              </li>
            ))}
          </ul>

          {(graph.nodes ?? []).length > 0 ? <details open>
            <summary>节点与证据</summary>
            <div className="delivery-table" role="region" aria-label="图谱实体，可横向滚动" tabIndex={0}><table className="table" aria-label="图谱实体"><thead><tr><th>实体</th><th>状态与详情</th><th>证据</th></tr></thead><tbody>{(graph.nodes ?? []).filter(node => (!entityType || node.type === entityType) && (!paperFilter || node.paper_id?.includes(paperFilter))).map(node => <tr key={node.node_id}>
              <td>{nodeLabel(graph, node.node_id)}</td>
              <td><span className="badge badge--warn">{GRAPH_STATUS[node.status] ?? node.status ?? '状态未知'}</span><details className="tech-details"><summary>实体技术详情</summary><p>{node.node_id} · {node.status ?? '状态未知'} · {node.canonical_key}</p></details></td>
              <td><EvidenceCitations evidenceIds={node.evidence_ids} projectId={projectId} label={`节点证据：${node.node_id}`} /></td>
            </tr>)}</tbody></table></div>
          </details> : null}

          {(graph.edges ?? []).length > 0 ? (
            <div className="delivery-table" role="region" aria-label="图谱关系，可横向滚动" tabIndex={0}><table className="table">
              <thead>
                <tr>
                  <th>来源实体</th>
                  <th>关系与状态</th>
                  <th>目标实体</th>
                  <th>证据</th>
                </tr>
              </thead>
              <tbody>
                {(graph.edges ?? []).filter(edge => (!relationType || edge.type === relationType) && (!paperFilter || [edge.source_id, edge.target_id].some(id => graph.nodes?.find(node => node.node_id === id)?.paper_id?.includes(paperFilter)))).map((edge) => (
                  <tr key={edge.edge_id}>
                    <td>{nodeLabel(graph, edge.source_id)}</td>
                    <td>
                      <span className="badge">{RELATION_LABELS[edge.type] ?? edge.type}</span>{' '}
                      <span className="badge badge--warn">{GRAPH_STATUS[edge.status] ?? edge.status ?? '状态未知'}</span>
                      {edge.source_level ? <span className="muted"> · {{ full_text: '全文', abstract: '摘要', metadata: '元数据', user_data: '用户资料' }[edge.source_level]}</span> : null}
                      <details className="tech-details"><summary>关系技术详情</summary><p>{edge.edge_id} · {edge.type} · {edge.status ?? '状态未知'}</p></details>
                    </td>
                    <td>{nodeLabel(graph, edge.target_id)}</td>
                    <td><EvidenceCitations evidenceIds={edge.evidence_ids} projectId={projectId} label={`关系证据：${edge.edge_id}`} /></td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          ) : (
            <p className="hint">暂无已校验的关系；不受证据支持的关系会被移除并提示原因。</p>
          )}

          {(graph.warnings ?? []).length > 0 ? (
            <ul className="notes">
              {(graph.warnings ?? []).map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          ) : null}
          <details open><summary>证据索引</summary><div className="delivery-table" role="region" aria-label="图谱证据，可横向滚动" tabIndex={0}><table className="table" aria-label="图谱证据"><thead><tr><th>原文引用</th><th>查看证据</th></tr></thead><tbody>{[...new Set([...(graph.nodes ?? []).flatMap(node => node.evidence_ids ?? []), ...(graph.edges ?? []).flatMap(edge => edge.evidence_ids ?? [])])].map(id => <tr key={id}><td>{id}</td><td><EvidenceCitations evidenceIds={[id]} projectId={projectId} label={`图谱证据：${id}`} /></td></tr>)}</tbody></table></div></details>
        </>
      ) : null}
    </section>
  )
}
