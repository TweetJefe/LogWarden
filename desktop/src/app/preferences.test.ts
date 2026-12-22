import { describe, expect, it } from 'vitest'
import { parsePreferences, resolveTheme } from './preferences'

describe('preferences', () => {
  it.each([null, 'undefined', 'null', '{"theme":"other","language":"xx"}'])('uses safe defaults for %s', stored => {
    expect(parsePreferences(stored)).toEqual({ theme: 'dark', language: 'en' })
  })

  it('only reads supported preferences', () => {
    expect(parsePreferences('{"language":"ru","theme":"system","other":12}'))
      .toEqual({ language: 'ru', theme: 'system' })
  })

  it('honors an explicit theme over the OS', () => {
    expect(resolveTheme('dark', true)).toBe('dark')
    expect(resolveTheme('light', false)).toBe('light')
    expect(resolveTheme('system', true)).toBe('light')
    expect(resolveTheme('system', false)).toBe('dark')
  })
})
