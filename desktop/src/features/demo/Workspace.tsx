import { useState } from 'react'
import { ArrowLeft, ArrowUpRight, ChevronRight, Search, SlidersHorizontal, X } from 'lucide-react'
import { Link } from 'react-router'
import { useTranslation } from 'react-i18next'
import { Button, Dialog, Segments } from '../../shared/ui'
import { filters, matchSamples, samples, services, type Filter, type Sample } from './data'
import './workspace.css'

function Status({ item }: { item: Sample }) {
  const { t } = useTranslation()
  return <span className="status" data-state={item.status}>{t(`state.${item.status}`)}</span>
}

function Details({ item, close }: { item: Sample; close: () => void }) {
  const { t } = useTranslation()
  return (
    <Dialog title={t(item.title)} onClose={close}>
      <div className="flex items-center justify-between">
        <span className="micro">{item.id}</span><Status item={item} />
      </div>
      <dl className="details">
        <dt>{t('service')}</dt><dd>{item.service}</dd>
        <dt>{t('code')}</dt><dd>{item.code}</dd>
        <dt>{t('count')}</dt><dd>{item.events}</dd>
      </dl>
      <div>
        <h3>{t('sample')}</h3>
        <code className="block rounded-xl p-4 text-sm">{item.log}</code>
      </div>
    </Dialog>
  )
}

export function Workspace({ onPreferences }: { onPreferences: () => void }) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [selection, setSelection] = useState<Sample>()
  const rows = matchSamples(filter, query, key => t(key))

  function search(value: string) {
    setQuery(value)
    setFilter('all')
  }

  return (
    <main className="workspace">
      <aside>
        <Link className="back" to="/"><ArrowLeft size={16} />{t('exit')}</Link>
        <h2 className="micro">{t('services')}</h2>
        {services.map(service => (
          <button type="button" className="service" key={service} onClick={() => search(service)}
            aria-label={t('showService', { name: service })} aria-pressed={query === service}>
            {service}
            <span>{samples.filter(item => item.service === service).length}</span>
          </button>
        ))}
        <Button variant="ghost" onClick={onPreferences}><SlidersHorizontal size={16} />{t('preferences')}</Button>
      </aside>

      <section>
        <div className="workspace-title">
          <h1>{t('incidents')} <sup>{rows.length}</sup></h1>
          <label className="query">
            <Search size={16} />
            <input aria-label={t('search')} placeholder={t('search')} value={query}
              onChange={event => setQuery(event.target.value)} />
            {query && <button aria-label={t('clear')} onClick={() => search('')}><X size={15} /></button>}
          </label>
        </div>

        <Segments label={t('status')} values={filters} value={filter}
          onChange={setFilter} display={value => t(value)} />

        <div className="incident-grid headings micro">
          <span>{t('incident')}</span><span>{t('service')}</span><span>{t('count')}</span><span>{t('status')}</span>
        </div>
        {rows.map(item => (
          <button type="button" className="incident-grid row" key={item.id} onClick={() => setSelection(item)}>
            <span className="grid gap-1">
              <span className="micro">{item.id} · HTTP {item.code}</span>
              <span>{t(item.title)}</span>
            </span>
            <span>{item.service}</span>
            <span>{item.events}</span>
            <Status item={item} />
            <ChevronRight size={16} aria-hidden="true" />
          </button>
        ))}
        {!rows.length && (
          <div className="empty">
            <p>{t('noMatches')}</p>
            <Button variant="outline" onClick={() => search('')}>{t('clear')} <ArrowUpRight size={16} /></Button>
          </div>
        )}
      </section>
      {selection && <Details item={selection} close={() => setSelection(undefined)} />}
    </main>
  )
}
