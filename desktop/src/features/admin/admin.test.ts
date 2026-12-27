import { describe, expect, it } from 'vitest'
import { freeOptions, profileChanges, providerChanges, selectFallback } from './Providers'
import type { Provider } from './types'

const current: Provider = {
  id: 'existing', name: 'Primary', provider_type: 'openrouter', base_url: null, output_mode: null,
  has_api_key: true, is_enabled: true, is_default: false, max_http_attempts_per_run: null,
  max_input_bytes_per_run: null, max_output_tokens_per_run: null, max_cost_per_run: '0.05',
}

function edit() {
  const form = new FormData()
  form.set('name', current.name)
  form.set('type', current.provider_type)
  form.set('enabled', 'on')
  form.set('cost', '0.05')
  form.set('key', '')
  return form
}

describe('Model profile timeout', () => {
  it('distinguishes a new value, an unchanged timeout and a reset to the server default', () => {
    const profile = {
      id: 'p1', name: 'Free Log Analyst', provider_type: 'openrouter', provider_id: 'c1', model_name: 'openrouter/free',
      temperature: null, max_output_tokens: null, is_enabled: true, provider_enabled: true, timeout_seconds: 180,
    }
    const form = new FormData()
    form.set('name', profile.name)
    form.set('model', profile.model_name)
    form.set('enabled', 'on')
    form.set('timeout', '180')
    expect(profileChanges(form, 'c1').timeout_seconds).toBe(180)
    expect(profileChanges(form, 'c1', profile)).toEqual({})
    form.set('timeout', '240')
    expect(profileChanges(form, 'c1', profile)).toEqual({ timeout_seconds: 240 })
    form.set('timeout', '')
    expect(profileChanges(form, 'c1', profile)).toEqual({ timeout_seconds: null })
  })
})

describe('Free model fallback', () => {
  it('only offers distinct free models other than the primary', () => {
    const models = ['vendor/main:free', 'vendor/paid', 'openrouter/free', 'vendor/b:free', 'vendor/b:free', 'x,y/z:free']
    expect(freeOptions('vendor/main:free', models)).toEqual(['openrouter/free', 'vendor/b:free'])
  })

  it('swaps priorities without duplicating a selected model', () => {
    const models: [string, string] = ['vendor/a:free', 'vendor/b:free']
    expect(selectFallback(models, 0, models[1])).toEqual([models[1], models[0]])
    expect(selectFallback(models, 0, '')).toEqual([models[1]])
    expect(selectFallback(models, 2, 'openrouter/free')).toEqual([...models, 'openrouter/free'])
  })

  it('submits ordered changes and explicitly clears saved models', () => {
    const form = edit()
    form.set('model', 'vendor/main:free')
    form.append('fallback', 'vendor/b:free')
    form.append('fallback', 'vendor/a:free')
    const profile = {
      id: 'm', name: current.name, provider_id: 'p', model_name: 'vendor/main:free', provider_type: 'openrouter',
      provider_enabled: true, is_enabled: true, temperature: null, max_output_tokens: null, timeout_seconds: null,
      free_fallback_models: ['vendor/b:free', 'vendor/a:free'],
    }
    expect(profileChanges(form, 'p').free_fallback_models).toEqual(profile.free_fallback_models)
    expect(profileChanges(form, 'p', profile)).toEqual({})
    form.delete('fallback')
    expect(profileChanges(form, 'p', profile)).toEqual({ free_fallback_models: [] })
    form.append('fallback', 'vendor/a:free')
    form.append('fallback', 'vendor/b:free')
    expect(profileChanges(form, 'p', profile)).toEqual({ free_fallback_models: ['vendor/a:free', 'vendor/b:free'] })
  })
})

describe('Provider edits', () => {
  it('keeps the existing secret when the key field is empty', () => {
    const form = edit()
    form.set('name', 'Updated')
    expect(providerChanges(form, current)).toEqual({ name: 'Updated' })
  })

  it('distinguishes replacing and explicitly clearing a key', () => {
    const form = edit()
    form.set('key', 'new-key')
    expect(providerChanges(form, current)).toEqual({ api_key: 'new-key' })
    form.set('clear', 'on')
    expect(providerChanges(form, current)).toEqual({ api_key: null })
  })

  it('preserves a zero-cost limit and sends null when removing the limit', () => {
    const form = edit()
    form.set('cost', '0')
    expect(providerChanges(form, current)).toEqual({ max_cost_per_run: '0' })
    form.set('cost', '')
    expect(providerChanges(form, current)).toEqual({ max_cost_per_run: null })
  })
})
