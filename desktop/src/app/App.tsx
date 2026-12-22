import { useEffect, useLayoutEffect, useState } from 'react'
import { Globe, Moon, SlidersHorizontal, Sun } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Navigate, Route, Routes, Link, useLocation } from 'react-router'
import { version } from '../../package.json'
import { Button, Dialog, Mark, Segments } from '../shared/ui'
import { Servers } from '../features/servers/Servers'
import { Welcome } from '../features/welcome/Welcome'
import { Workspace } from '../features/demo/Workspace'
import { languages, readPreferences, resolveTheme, savePreferences, themes } from './preferences'

const names = { en: 'English', ru: 'Русский' }
const media = window.matchMedia('(prefers-color-scheme: light)')

export function App() {
  const { t, i18n } = useTranslation()
  const [settings, setSettings] = useState(readPreferences)
  const [light, setLight] = useState(media.matches)
  const [connected, setConnected] = useState(false)
  const [persistent, setPersistent] = useState(true)
  const [panel, setPanel] = useState<'preferences' | 'about' | null>(null)
  const location = useLocation()
  const home = location.pathname === '/'
  const section = location.pathname === '/servers' ? (connected ? 'workspace' : 'servers') : 'demo'
  const theme = resolveTheme(settings.theme, light)
  const next = theme === 'dark' ? 'light' : 'dark'
  const toggleLabel = t('switchTheme', { theme: t(next) })
  const preferences = () => setPanel('preferences')
  const close = () => setPanel(null)

  useEffect(() => {
    const update = () => setLight(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme
    document.documentElement.lang = settings.language
  }, [theme, settings.language])

  useLayoutEffect(() => {
    if (i18n.language !== settings.language) void i18n.changeLanguage(settings.language)
    setPersistent(savePreferences(settings))
  }, [settings, i18n])

  useEffect(() => {
    document.title = home ? 'LogWarden' : `LogWarden · ${t(section)}`
  }, [home, section, t])

  useEffect(() => {
    setPanel(null)
    window.scrollTo(0, 0)
  }, [location.pathname])

  return (
    <div className={home ? 'shell home' : 'shell'}>
      <header className="topbar">
        <Link to="/" className="signature" aria-label="LogWarden">
          <Mark />
          <span className="micro">{home ? t('desktop') : t(section)}</span>
        </Link>
        <div className="toolbar">
          <Button variant="icon" aria-label={t('preferences')} onClick={preferences}>
            <SlidersHorizontal size={17} />
          </Button>
          <label className="language">
            <Globe size={17} />
            <span>{settings.language.toUpperCase()}</span>
            <select
              aria-label={t('language')}
              value={settings.language}
              onChange={event => {
                const language = languages.find(item => item === event.target.value)
                if (language) setSettings({ ...settings, language })
              }}
            >
              {languages.map(lang => <option key={lang} value={lang}>{names[lang]}</option>)}
            </select>
          </label>
          <span className="separator" />
          <Button variant="icon" aria-label={toggleLabel} title={toggleLabel}
            onClick={() => setSettings({ ...settings, theme: next })}>
            {theme === 'dark' ? <Sun size={21} /> : <Moon size={20} />}
          </Button>
        </div>
      </header>

      <Routes>
        <Route path="/" element={<Welcome />} />
        <Route path="/servers" element={<Servers setConnected={setConnected} />} />
        <Route path="/demo" element={<Workspace onPreferences={preferences} />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>

      <footer>
        <button type="button" onClick={() => setPanel('about')}>{t('about')}</button>
        <div className="edition micro">
          <span>LW—{version}</span>
          <span className="barcode" aria-hidden="true" />
        </div>
      </footer>

      {panel === 'preferences' && (
        <Dialog title={t('preferences')} onClose={close}>
          <div className="setting">
            <h3>{t('appearance')}</h3>
            <Segments values={themes} label={t('appearance')} value={settings.theme} display={value => t(value)}
              onChange={theme => setSettings({ ...settings, theme })} />
          </div>
          <div className="setting">
            <h3>{t('language')}</h3>
            <Segments values={languages} label={t('language')} value={settings.language} display={value => names[value]}
              onChange={language => setSettings({ ...settings, language })} />
          </div>
          {!persistent && <p role="status">{t('localOnly')}</p>}
          <Button onClick={close}>{t('done')}</Button>
        </Dialog>
      )}
      {panel === 'about' && (
        <Dialog title={t('about')} onClose={close}>
          <p>{t('aboutText')}</p>
          <span className="micro">LogWarden Desktop / v{version}</span>
        </Dialog>
      )}
    </div>
  )
}
