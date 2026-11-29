import { useRef, useState } from 'react'

import {
  artifactUrl,
  columnNames,
  createPlot,
  numericColumns,
  previewDataset,
  uploadDataset,
  type Aggregation,
  type ChartType,
  type DatasetPreview,
  type DatasetSummary,
  type ErrorBar,
  type PlotArtifacts,
} from '../../api/plots'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import './PlotPanel.css'

const sources: Record<string, string> = {
  uploaded: '用户上传数据',
  verified_paper_table: '论文表格（已核对）',
  digitized_approximation: '数字化近似（非精确原表）',
  synthetic_demo: '示例合成数据（非真实实验）',
}
const charts: Record<ChartType, string> = {
  bar: '柱图',
  line: '折线图',
  scatter: '散点图',
  box: '箱线图',
}
const aggregations: Record<Aggregation, string> = {
  none: '不聚合',
  mean: '平均值',
  sum: '总和',
  count: '计数',
}
const errors: Record<ErrorBar, string> = {
  none: '无',
  std: '标准差',
  sem: '均值标准误',
}
const types: Record<string, string> = {
  number: '数值',
  string: '文本',
  date: '日期',
  empty: '空列',
}

export function PlotPanel({ projectId }: { projectId: string }) {
  return <PlotWorkflow key={projectId} projectId={projectId} />
}

function PlotWorkflow({ projectId }: { projectId: string }) {
  const [dataset, setDataset] = useState<DatasetSummary | null>(null)
  const [preview, setPreview] = useState<DatasetPreview | null>(null)
  const [chartType, setChartType] = useState<ChartType>('bar')
  const [aggregation, setAggregation] = useState<Aggregation>('mean')
  const [errorBar, setErrorBar] = useState<ErrorBar>('none')
  const [x, setX] = useState('')
  const [y, setY] = useState('')
  const [title, setTitle] = useState('')
  const [units, setUnits] = useState('')
  const [sourceKind, setSourceKind] = useState('uploaded')
  const [artifacts, setArtifacts] = useState<PlotArtifacts | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [phase, setPhase] = useState<'upload' | 'render' | 'preview'>('upload')
  const [busy, setBusy] = useState(false)
  const pending = useRef<{ file: File; source: string } | null>(null)
  const lastRequest = useRef<Parameters<typeof createPlot>[1] | null>(null)

  const loadPreview = async (summary: DatasetSummary) => {
    setPhase('preview')
    setPreview(await previewDataset(projectId, summary.dataset_id))
  }

  const upload = async (file: File, source = sourceKind) => {
    pending.current = { file, source }
    setBusy(true)
    setError(null)
    setDataset(null)
    setPreview(null)
    setArtifacts(null)
    setX('')
    setY('')
    setPhase('upload')
    try {
      const summary = await uploadDataset(projectId, file, source)
      setDataset(summary)
      const nums = numericColumns(summary)
      setY(nums[0] ?? '')
      setX(columnNames(summary).find((name) => name !== nums[0]) ?? '')
      setErrorBar('none')
      await loadPreview(summary)
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  const validateMapping = () => {
    if (!dataset) return '请先上传并核对数据。'
    if (!x || !y) return '请选择横轴和数值纵轴。'
    if (x === y) return '横轴与纵轴必须使用不同的列。'
    if (['line', 'scatter'].includes(chartType) && !numericColumns(dataset).includes(x)) {
      return '折线图和散点图的横轴必须为数值列。'
    }
    if (chartType === 'box' && (aggregation !== 'none' || errorBar !== 'none')) {
      return '箱线图使用原始分布，请关闭聚合和误差线。'
    }
    if (aggregation === 'none' && errorBar !== 'none') {
      return '误差线需要聚合重复测量，请选择平均值或总和。'
    }
    if (aggregation === 'count' && ['bar', 'line'].includes(chartType)) {
      return '柱图和折线图不支持计数聚合。'
    }
    return ''
  }
  const validation = validateMapping()

  const renderPlot = async (isRetry = false) => {
    if (!dataset || (!isRetry && validation)) return
    const request = isRetry && lastRequest.current
      ? lastRequest.current
      : {
          dataset_id: dataset.dataset_id,
          chart_type: chartType,
          x,
          y,
          aggregation,
          error_bar: errorBar,
          title,
          units,
        }
    lastRequest.current = request
    setPhase('render')
    setBusy(true)
    setError(null)
    setArtifacts(null)
    try {
      setArtifacts(await createPlot(projectId, request))
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  const retry = () => {
    if (phase === 'upload' && pending.current) {
      void upload(pending.current.file, pending.current.source)
    } else if (phase === 'render') {
      void renderPlot(true)
    } else if (dataset) {
      setBusy(true)
      setError(null)
      void loadPreview(dataset)
        .catch(setError)
        .finally(() => setBusy(false))
    }
  }

  return (
    <section className="panel plot-workflow">
      <p className="hint">上传真实数据，核对列映射，再生成可复现的静态图表。</p>
      <section>
        <h2>1 · 上传与核对数据</h2>
        <div className="plot-fields">
          <label>
            数据来源
            <select
              className="input"
              value={sourceKind}
              disabled={busy}
              onChange={(event) => setSourceKind(event.target.value)}
            >
              {Object.entries(sources).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            数据文件
            <input
              className="input"
              type="file"
              accept=".csv,.json,text/csv,application/json"
              disabled={busy}
              onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) void upload(file)
                event.target.value = ''
              }}
            />
          </label>
        </div>
        {!dataset && !busy ? <p>支持 CSV、JSON；尚未读取数据。</p> : null}
        {dataset ? (
          <>
            <p>
              {dataset.name} · {dataset.schema.row_count} 行 · {dataset.schema.columns.length} 列 · {sources[dataset.source_kind]}
            </p>
            <div className="plot-table" tabIndex={0} role="region" aria-label="真实数据预览">
              <table>
                <caption>真实样本（最多前 5 行），列类型与缺失值</caption>
                <thead>
                  <tr>
                    {dataset.schema.columns.map((column) => (
                      <th key={column.name}>
                        {column.name}
                        <small>
                          {types[column.type]} · 缺失 {column.missing}
                        </small>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {preview?.rows.map((row, index) => (
                    <tr key={index}>
                      {dataset.schema.columns.map((column) => (
                        <td key={column.name}>{row[column.name] || '—'}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!preview ? <p>尚未取得样本预览；不会填充示例数据。</p> : null}
          </>
        ) : null}
      </section>
      <div className="plot-workspace">
        <section>
          <h2>2 · 图表与列映射</h2>
          {dataset ? (
            <fieldset disabled={busy} className="plot-controls">
              <label>
                图表类型
                <select
                  className="input"
                  value={chartType}
                  onChange={(event) => {
                    const type = event.target.value as ChartType
                    setChartType(type)
                    if (type === 'box') {
                      setAggregation('none')
                      setErrorBar('none')
                    }
                  }}
                >
                  {Object.entries(charts).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <p className="hint">
                {chartType === 'bar'
                  ? '比较不同类别的数值。'
                  : chartType === 'line'
                    ? '查看数值横轴上的变化趋势。'
                    : chartType === 'scatter'
                      ? '查看两个数值变量的关系。'
                      : '按横轴分组展示原始测量值的分布，不以聚合值代替原始数据。'}
              </p>
              <label>
                横轴列
                <select
                  className="input"
                  value={x}
                  onChange={(event) => setX(event.target.value)}
                >
                  <option value="">请选择</option>
                  {columnNames(dataset).map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                </select>
              </label>
              <label>
                纵轴列（数值）
                <select
                  className="input"
                  value={y}
                  onChange={(event) => setY(event.target.value)}
                >
                  <option value="">请选择</option>
                  {numericColumns(dataset).map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                </select>
              </label>
              <label>
                图表标题
                <input
                  className="input"
                  value={title}
                  maxLength={200}
                  onChange={(event) => setTitle(event.target.value)}
                />
              </label>
              <label>
                单位
                <input
                  className="input"
                  value={units}
                  maxLength={40}
                  onChange={(event) => setUnits(event.target.value)}
                />
              </label>
              <details>
                <summary>高级统计设置</summary>
                <label>
                  聚合方式
                  <select
                    className="input"
                    value={aggregation}
                    onChange={(event) => setAggregation(event.target.value as Aggregation)}
                  >
                    {Object.entries(aggregations).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  误差线
                  <select
                    className="input"
                    value={errorBar}
                    onChange={(event) => setErrorBar(event.target.value as ErrorBar)}
                  >
                    {Object.entries(errors).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <p className="hint">
                  误差线需要同组重复测量，后端会对完整数据最终校验。不聚合时每组取首个值。
                </p>
              </details>
              {validation ? <p role="status">{validation}</p> : null}
              <button
                className="button button--primary"
                type="button"
                disabled={busy || !!validation}
                onClick={() => void renderPlot()}
              >
                生成图表
              </button>
            </fieldset>
          ) : (
            <p>上传数据后可选择映射。</p>
          )}
        </section>
        <section>
          <h2>3 · 静态预览与下载</h2>
          {busy ? (
            <p role="status">{phase === 'render' ? '正在生成图表…' : '正在读取与核对数据…'}</p>
          ) : null}
          {artifacts ? (
            <>
              <p>来源：{dataset ? sources[dataset.source_kind] : ''}。预览为静态图片。</p>
              {artifacts.png_artifact_id ? (
                <img
                  className="plot__image"
                  src={artifactUrl(projectId, artifacts.png_artifact_id)}
                  alt="生成的静态图表"
                />
              ) : null}
              <div className="row">
                {[
                  ['下载 PNG', artifacts.png_artifact_id],
                  ['下载 SVG', artifacts.svg_artifact_id],
                ].map(([label, id]) =>
                  id ? (
                    <a
                      className="button"
                      key={label}
                      href={artifactUrl(projectId, id)}
                      download
                    >
                      {label}
                    </a>
                  ) : null,
                )}
              </div>
              <details>
                <summary>复现文件</summary>
                {[
                  ['下载脚本 figure.py', artifacts.script_artifact_id],
                  ['下载数据清单 data_manifest.json', artifacts.manifest_artifact_id],
                ].map(([label, id]) =>
                  id ? (
                    <a
                      className="button button--tiny"
                      key={label}
                      href={artifactUrl(projectId, id)}
                      download
                    >
                      {label}
                    </a>
                  ) : null,
                )}
              </details>
              {artifacts.warnings?.map((warning) => (
                <p key={warning}>{warning}</p>
              ))}
            </>
          ) : !busy ? (
            <p>生成后在此查看真实图表与下载文件。</p>
          ) : null}
        </section>
      </div>
      {error ? (
        <ErrorPanel
          error={error}
          title={
            phase === 'upload'
              ? '上传数据失败'
              : phase === 'preview'
                ? '读取样本失败'
                : '生成图表失败'
          }
          onRetry={retry}
        />
      ) : null}
    </section>
  )
}
