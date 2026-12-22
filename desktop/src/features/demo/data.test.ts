import { expect, it } from 'vitest'
import { matchSamples, samples } from './data'

it('combines service and status filters', () => {
  const rows = matchSamples('open', '  PAYMENTs ', key => key)
  expect(rows.map(item => item.id)).toEqual(['INC-024'])
})

it('matches localized titles and returns empty results for unknown queries', () => {
  expect(matchSamples('all', 'Ошибка', () => 'Ошибка').length).toBe(samples.length)
  expect(matchSamples('all', '999', key => key)).toEqual([])
})
