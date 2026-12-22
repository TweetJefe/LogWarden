import { describe, expect, it } from 'vitest'
import { availableProfiles, selectedSource, sourceFields } from './automaticModel'

describe('automatic investigation source', () => {
  const legacy = { auto_model_profile_id: null, auto_openrouter_model: 'openrouter/free' }
  const saved = { auto_model_profile_id: 'p1', auto_openrouter_model: null }
  const local = { auto_model_profile_id: null, auto_openrouter_model: null }

  it('preserves the current selection even before profiles finish loading', () => {
    for (const item of [legacy, saved, local]) {
      expect(sourceFields(selectedSource(item), item)).toEqual(item)
    }
  })

  it('clears the previous route when switching to a profile or local analysis', () => {
    expect(sourceFields('p1', legacy)).toEqual(saved)
    expect(sourceFields('', saved)).toEqual(local)
    expect(sourceFields('', legacy)).toEqual(local)
    expect(sourceFields(selectedSource())).toEqual(local)
  })

  it('only offers profiles with an enabled connection', () => {
    const active = {
      id: 'p1', name: 'Test', model_name: 'openrouter/free', provider_id: 'c1', provider_type: 'openrouter',
      max_output_tokens: 4096, temperature: null, timeout_seconds: 180, is_enabled: true, provider_enabled: true,
    }
    expect(availableProfiles([
      active, { ...active, is_enabled: false }, { ...active, provider_enabled: false },
    ])).toEqual([active])
  })
})
