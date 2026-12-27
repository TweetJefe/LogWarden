import { createInstance } from 'i18next'
import { I18nextProvider } from 'react-i18next'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { GenerationAttempt, ModelStep } from './data'
import { GenerationHistory } from './Investigation'
import { enOperations, ruOperations } from './translations'

const first: GenerationAttempt = {
  stage: 'log', http_attempt: 1, fallback_index: 0, max_tokens: 4096, finish_reason: 'tool_call',
}

async function render(attempts: GenerationAttempt[], lng = 'en', failed = true, fallback?: string, steps?: ModelStep[]) {
  const i18n = createInstance()
  await i18n.init({ lng, resources: { en: { translation: enOperations }, ru: { translation: ruOperations } } })
  return renderToStaticMarkup(<I18nextProvider i18n={i18n}>
    <GenerationHistory attempts={attempts} failed={failed} fallback={fallback} steps={steps}/>
  </I18nextProvider>)
}

it('opens failed attempts and separates reasoning from the total without double counting', async () => {
  const html = await render([
    { ...first, diagnostics: { outcome: 'invalid_format', input_tokens: 32, output_tokens: 42, reasoning_tokens: 0 } },
    { ...first, http_attempt: 2, finish_reason: 'length',
      diagnostics: { outcome: 'truncated', input_tokens: 64, output_tokens: 4096, reasoning_tokens: 4000 } },
  ])
  expect(html).toContain('open=""')
  expect(html).toContain('Invalid report format')
  expect(html).toContain('Output limit reached')
  expect(html).toContain('4096 / 4096')
  expect(html).toContain('Of which reasoning · 0')
  expect(html).toContain('Of which reasoning · 4000')
})

it('distinguishes a rate limit from a token limit', async () => {
  const html = await render([{ ...first, finish_reason: 'error', diagnostics: {
    outcome: 'provider_error', http_status: 429, input_tokens: null, output_tokens: null, reasoning_tokens: null,
  } }])
  expect(html).toContain('Provider rate limit reached · HTTP 429')
  expect(html).toContain('Token usage unavailable')
  expect(html).not.toContain('4096')
})

it('explains a completed local fallback even with no historic response details', async () => {
  const html = await render([first], 'en', false, 'openrouter_rate_limit')
  expect(html).toContain('Analyzed locally without AI')
  expect(html).toContain('open=""')
  expect(html).toContain('OpenRouter limited requests')
  expect(await render([], 'ru', false, 'openrouter_rate_limit')).toContain('Локальный анализ без ИИ')
})

it('matches models by stage and fallback index and only announces a completed switch', async () => {
  const steps = [
    { stage: 'log', status: 'failed', fallback_index: 0, model_name: 'vendor/first:free' },
    { stage: 'git', status: 'failed', fallback_index: 1, model_name: 'other', fallback_trigger: 'http_429' },
    { stage: 'log', status: 'completed', fallback_index: 1, model_name: 'vendor/second:free', fallback_trigger: 'http_429' },
  ]
  const html = await render([first, { ...first, fallback_index: 1 }], 'en', false, undefined, steps)
  expect(html.split('<details')[0]).toContain('Completed with a fallback after HTTP 429')
  expect(html.split('<details')[0]).toContain('vendor/second:free')
  expect(html.split('<details')[1]).toContain('vendor/first:free')
  expect(html.split('<details')[1]).toContain('vendor/second:free')
  expect(html).not.toContain('other')
})

it('preserves legacy finish reasons without inventing token counts', async () => {
  expect(await render([])).toBe('')
  const html = await render([first], 'ru', false)
  expect(html).not.toContain('open=""')
  expect(html).toContain('Вызов инструмента')
  expect(html).toContain('— / 4096')
  expect(html).not.toContain('Из них на рассуждения')
})
