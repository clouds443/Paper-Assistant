import { tableLocator } from '../../api/tableLocator'
import type {EvidenceRef} from '../../api/endpoints'

export function TableEvidence({evidence}:{evidence:EvidenceRef}) {
  const table = tableLocator(evidence)
  if (!table) return null
  return <section className="table-evidence" aria-label="表格证据" data-precision={table.precision}>
    <h3>{{cell:'单元格定位',caption:'表注原文',table:'表格区域定位',page:'仅定位到原页'}[table.precision]}</h3>
    {table.table_label && <strong>{table.table_label}</strong>}
    {table.caption && <p>{table.caption}</p>}
    {table.precision==='cell' ? <dl>
      <dt>行名</dt><dd>{table.row_label}</dd>
      <dt>列头</dt><dd>{table.column_path?.join(' › ')}</dd>
      <dt>选中值</dt><dd><strong>{table.value}</strong>{table.unit && <> <span>{table.unit}</span></>}</dd>
    </dl> : table.precision==='caption' ? !!table.column_headers?.length && <dl><dt>原表列头</dt><dd>{table.column_headers.join(' · ')}</dd></dl> : <p>单元格行列关系待核对，可打开原页查看。</p>}
    {!!table.footnotes?.length && <details><summary>表注</summary><ul>{table.footnotes.map((note,i)=><li key={i}>{note}</li>)}</ul></details>}
  </section>
}
