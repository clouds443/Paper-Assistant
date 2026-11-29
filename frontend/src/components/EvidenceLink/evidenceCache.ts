import { getEvidence, getPaper, type EvidenceRef, type PaperView } from '../../api/endpoints'

/** Shared requests belong to the provider; an individual trigger never aborts them. */
class ResourceCache<T> {
  readonly values = new Map<string, T>()
  private readonly pending = new Map<string, Promise<T>>()

  get(id: string, fetch: () => Promise<T>): Promise<T> {
    const cached = this.values.get(id)
    if (cached) return Promise.resolve(cached)
    const pending = this.pending.get(id)
    if (pending) return pending
    const request = fetch().then(value => {
      const result = this.values.get(id) ?? value
      this.values.set(id, result)
      return result
    }).finally(() => this.pending.delete(id))
    this.pending.set(id, request)
    return request
  }
}

export class EvidenceCache {
  private readonly evidence = new ResourceCache<EvidenceRef>()
  private readonly papers = new ResourceCache<PaperView>()

  seed(items: readonly EvidenceRef[]) {
    for (const item of items) this.evidence.values.set(item.evidence_id, item)
  }

  resolve(id: string) {
    return this.evidence.get(id, async () => {
      const evidence = await getEvidence(id)
      if (evidence.evidence_id !== id) throw new Error('返回的证据与请求不匹配')
      return evidence
    })
  }

  source(id: string) {
    return this.papers.get(id, () => getPaper(id))
  }
}
