export const themes = ['dark', 'light', 'system'] as const
export const languages = ['en', 'ru'] as const

export type Preferences = {
  theme: (typeof themes)[number]
  language: (typeof languages)[number]
}

const key = 'logwarden.preferences.v1'

export function parsePreferences(value: string | null): Preferences {
  const defaults: Preferences = { theme: 'dark', language: 'en' }
  try {
    const saved = JSON.parse(value ?? '{}')
    return {
      theme: themes.find(value => value === saved?.theme) ?? defaults.theme,
      language: languages.find(value => value === saved?.language) ?? defaults.language,
    }
  } catch {
    return defaults
  }
}

export function readPreferences() {
  try {
    return parsePreferences(localStorage.getItem(key))
  } catch {
    return parsePreferences(null)
  }
}

export function savePreferences(value: Preferences) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
    return true
  } catch {
    return false
  }
}

export function resolveTheme(theme: Preferences['theme'], light: boolean) {
  return theme === 'system' ? (light ? 'light' : 'dark') : theme
}
