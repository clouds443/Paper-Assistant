import { CitationText } from './CitationText'
import type { Mention } from '../../api/citations'

import type { ContentView, ParsedBlock } from '../../api/endpoints'
import type { BBox } from './types'

const KIND_LABELS: Record<string, string> = {
  heading: '标题',
  text: '正文',
  caption: '图注',
  figure: '图',
  table: '表',
  formula: '公式',
  list: '列表',
}

export function AnalysisPanel({
  content,
  activeBlockId,
  activeSpan,
  onSelectBlock,
  mentions = [], onCitation,
}: {
  mentions?: Mention[]
  onCitation?: (mention:Mention)=>void
  content: ContentView | null
  activeBlockId: string | null
  activeSpan?: { start: number; end: number } | null
  onSelectBlock: (block: ParsedBlock) => void
}) {
  if (!content) {
    return (
      <section className="panel">
        <h2>结构化内容</h2>
        <p className="hint">正在加载解析结果…</p>
      </section>
    )
  }

  const quality = content.quality
  const notes = quality.notes ?? []
  const emptyPages = quality.empty_pages ?? []

  return (
    <section className="panel">
      <h2>
        结构化内容 <span className="muted">第 {(content.page_index ?? 0) + 1} 页</span>
      </h2>

      <div className="quality">
        <span className={`badge badge--${quality.status === 'parsed' ? 'ok' : 'warn'}`}>
          {quality.status}
        </span>
        <span className="muted">
          可解析文本页 {quality.text_pages}/{quality.page_count}
          {emptyPages.length > 0
            ? `，空文本页：${emptyPages.map((index) => index + 1).join(', ')}`
            : ''}
        </span>
        {notes.length > 0 ? (
          <ul className="notes">
            {notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        ) : null}
      </div>

      {content.status === 'needs_ocr' ? (
        <p className="hint">
          该 PDF 没有可提取文本（可能是扫描件）。未启用 OCR 时不会生成“全文精读”结果。
        </p>
      ) : null}

      <ol className="blocks">
        {content.blocks.map((block) => {
          const sectionPath = block.section_path ?? []
          return (
            <li
              key={block.block_id}
              className={`block block--${block.kind} ${
                block.block_id === activeBlockId ? 'block--active' : ''
              }`}
            >
              <div className="block__meta">
                <span className="badge">{KIND_LABELS[block.kind] ?? block.kind}</span>
                <details className="tech-details"><summary>块详情</summary><code>{block.block_id}</code></details>
                {sectionPath.length > 0 ? (
                  <span className="muted">{sectionPath.join(' › ')}</span>
                ) : null}
                <button
                  type="button"
                  className="button button--tiny"
                  onClick={() => onSelectBlock(block)}
                >
                  定位
                </button>
              </div>
              <p className="block__text"><CitationText text={block.text} blockId={block.block_id} mentions={mentions} highlight={block.block_id===activeBlockId?activeSpan:null} onOpen={mention=>onCitation?.(mention)}/></p>
            </li>
          )
        })}
        {content.blocks.length === 0 ? <li className="hint">本页没有可显示文本块</li> : null}
      </ol>

      {content.sections.length > 0 ? (
        <details className="sections">
          <summary>章节结构（{content.sections.length} 个顶层章节）</summary>
          <ul>
            {content.sections.map((section) => (
              <li key={section.block_id}>
                {section.title}
                {(section.children ?? []).length > 0 ? (
                  <ul>
                    {(section.children ?? []).map((child) => (
                      <li key={child.block_id}>{child.title}</li>
                    ))}
                  </ul>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

    </section>
  )
}

export function blockBBox(block: ParsedBlock): BBox {
  return {
    x0: block.bbox.x0,
    y0: block.bbox.y0,
    x1: block.bbox.x1,
    y1: block.bbox.y1,
  }
}
