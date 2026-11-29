import type { RunSummary } from '../../api/endpoints'

const TOKEN_FIELDS = [
  ['input_tokens', '输入'],
  ['output_tokens', '输出'],
  ['total_tokens', '合计'],
] as const

export function RunUsage({ run }: { run: RunSummary }) {
  const usage = run.usage
  const isLedger = run.usage_source === 'request_ledger_v1' && run.usage_scope === 'run_all_requests'
  const isLegacy = run.usage_source === 'legacy_reported' && run.usage_scope === 'legacy'
  const count = (key: string): number | undefined => {
    const value = usage?.[key]
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined
  }
  const display = (key: string) => count(key) ?? '未知'
  const attempts = count('request_attempts') ?? count('occupied')
  const tokensComplete = attempts !== undefined && attempts > 0 && TOKEN_FIELDS.every(([key]) =>
    count(`${key}_known_requests`) === attempts && count(key) !== undefined,
  )

  return (
    <section aria-label="任务用量">
      <h3>任务用量</h3>
      {usage && isLedger ? (
        <>
          <p className="hint">请求账本 · 本次任务全部请求</p>
          <p>实际请求尝试：{attempts ?? '未知'} 次</p>
          <p className="hint">规划器：{display('planner_requests')} 次 · 执行步骤：{display('step_requests')} 次</p>
          <p className="hint">HTTP：{display('http_requests')} 次 · Fake（模拟）：{display('fake_requests')} 次</p>
          <p className="hint">已预留：{display('reserved')} 次 · 结果未知：{display('unknown')} 次 · 失败：{display('failed')} 次</p>
          <p className="hint">已预留、结果未知和失败的请求均占用请求预算；请求次数不等于成功次数。</p>
          {TOKEN_FIELDS.map(([key, label]) => {
            const known = count(`${key}_known_requests`)
            const value = known !== undefined && known > 0 ? display(key) : '未知'
            return (
              <p className="hint" key={key}>
                已知{label} token：{value}（{known ?? '未知'}/{attempts ?? '未知'} 次请求已知）
              </p>
            )
          })}
          {!tokensComplete ? <p className="hint">token 用量不完整或未知，已知部分不能代表全部用量。</p> : null}
        </>
      ) : usage && isLegacy ? (
        <>
          <p className="hint">历史上报用量（旧口径）</p>
          <p className="hint">历史上报调用数：{display('llm_calls')}</p>
          <p className="hint">历史上报 token：输入 {display('input_tokens')} · 输出 {display('output_tokens')} · 合计 {display('total_tokens')}</p>
          <p className="hint">无法确认全部实际请求或 token 完整性，也无法拆分规划器、步骤及 HTTP/Fake 来源。</p>
        </>
      ) : (
        <p className="hint">用量暂不可用：缺少可确认的统计来源或范围。</p>
      )}
      <p className="hint">token 仅为返回的已知用量，不代表计费金额；Fake 为模拟请求，不代表 HTTP 调用。</p>
    </section>
  )
}
