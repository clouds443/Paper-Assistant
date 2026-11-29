import { expect, it, vi } from 'vitest'
import { apiRequest } from '../src/api/client'
import { buildCitationIndex } from '../src/api/citations'
vi.mock('../src/api/client', () => ({ apiRequest: vi.fn().mockResolvedValue({ run_id:'r' }) }))

it('explicit reader retry requests a new attempt for a failed index, with transport cancellation', async () => {
  const signal = new AbortController().signal
  await buildCitationIndex('p','a','v',signal)
  expect(apiRequest).toHaveBeenCalledWith('/api/v1/projects/p/papers/a/citation-index',{
    method:'POST',body:{version_id:'v',force:false,retry_failed:true},signal,
  })
})
