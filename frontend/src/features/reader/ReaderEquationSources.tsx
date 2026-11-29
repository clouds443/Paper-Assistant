import { useEffect, useState } from 'react'
import { getEvidence, type EvidenceRef } from '../../api/endpoints'

/** Receipts store opaque evidence IDs; verify each locator in its original version. */
export function useReaderEquations(ids: string[], version: string) {
  const key = JSON.stringify([version, [...new Set(ids.filter(id => id.startsWith('eq:')))]])
  const [loaded, setLoaded] = useState<{key:string; refs:EvidenceRef[]; failed:boolean} | null>(null)
  useEffect(() => {
    const [, candidates] = JSON.parse(key) as [string,string[]]
    if (!candidates.length) return
    const abort = new AbortController()
    void Promise.allSettled(candidates.map(id => getEvidence(id, abort.signal))).then(results => {
      if (abort.signal.aborted) return
      const refs = results.flatMap((r,i) => r.status === 'fulfilled' && r.value.evidence_id === candidates[i]
        && r.value.document_version_id === version && r.value.equation_locator ? [r.value] : [])
      setLoaded({key, refs, failed:refs.length !== candidates.length})
    })
    return () => abort.abort()
  }, [key, version])
  return loaded?.key === key ? loaded : null
}
