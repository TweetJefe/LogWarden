import { describe, expect, it } from 'vitest'
import { providerChanges } from './Providers'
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
