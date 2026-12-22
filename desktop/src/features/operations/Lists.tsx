import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ArrowRight, ChevronRight, RefreshCw, Search } from 'lucide-react'
import { call } from '../../shared/client'
import { Button, Segments } from '../../shared/ui'
import { active, phase, statuses, type Incident, type Run, type Status } from './data'
import { Badge, Feedback, Loading, Stamp, useDesk, useLoad } from './shared'
import { NewIncident } from './forms'

export function IncidentRows({ rows }: { rows: Incident[] }) {
  const { t } = useTranslation()
  const { go } = useDesk()
  return rows.length ? rows.map(item => (
    <button className="op-row" key={item.id} onClick={() => go({ view: 'incident', id: item.id })}>
      <span className="op-name">
        <small>{item.service_name} {item.error_code && ' · HTTP ' + item.error_code}</small>
        <strong>{item.description}</strong>
      </span>
      <span className="op-count">{t('eventCount', { count: item.occurrence_count })}</span>
      <Stamp value={item.created_at} />
      <Badge state={item.status} /><ChevronRight size={16}/>
    </button>
  )) : <p className="op-empty">{t('noIncidents')}</p>
}

export function RunRows({ rows }: { rows: Run[] }) {
  const { t } = useTranslation()
  const { go, canManage } = useDesk()
  return rows.length ? rows.map(item => (
    <button className="op-row" key={item.id} disabled={!canManage}
      onClick={() => go({ view: 'run', id: item.id })}>
      <span className="op-name">
        <small>{item.model_provider} · {item.id.slice(-8)}</small>
        <strong>{item.model_name}</strong>
      </span>
      <span className="op-count">{t('incident')} · {item.incident_id.slice(-8)}</span>
      <Stamp value={item.created_at} />
      <Badge state={phase(item)}/>{canManage && <ChevronRight size={16}/>}
    </button>
  )) : <p className="op-empty">{t('noRuns')}</p>
}

export function Refresh({ task }: { task: { busy: boolean; reload: () => void } }) {
  const { t } = useTranslation()
  return <Button variant="icon" aria-label={t('refresh')} disabled={task.busy} onClick={task.reload}>
    <RefreshCw size={17} />
  </Button>
}

export function Dashboard() {
  const { t } = useTranslation()
  const { go } = useDesk()
  const task = useLoad(async () => {
    const incidents = await call('incidents', {})
    const runs = await call('runs', { limit: 4 })
    return { incidents, runs }
  }, data => data.runs.items.some(active))
  const data = task.value
  return <>
    <div className="op-tools">
      <h1>{t('dashboard')}</h1>
      <Refresh task={task}/><NewIncident/>
    </div>
    {!data ? <Loading task={task}/> : <>
      <Feedback error={task.error} retry={task.reload}/>
      <div className="op-caption micro">{t('latestCount', { count: data.incidents.items.length })}</div>
      <div className="op-metrics">
        {statuses.map(status => (
          <button key={status} onClick={() => go({ view: 'incidents', status })}>
            <Badge state={status}/>
            <strong>{data.incidents.items.filter(row => row.status === status).length}</strong>
          </button>
        ))}
      </div>
      <div className="op-tools">
        <h2>{t('recentIncidents')}</h2>
        <button onClick={() => go({ view: 'incidents' })}>{t('seeAll')}<ArrowRight size={14}/></button>
      </div>
      <IncidentRows rows={data.incidents.items.slice(0, 4)}/>
      <div className="op-tools">
        <h2>{t('recentRuns')}</h2>
        <button onClick={() => go({ view: 'runs' })}>{t('seeAll')}<ArrowRight size={14}/></button>
      </div>
      <RunRows rows={data.runs.items}/>
    </>}
  </>
}

function IncidentTable({ status }: { status?: Status }) {
  const { t } = useTranslation()
  const [offset, setOffset] = useState(0)
  const [query, setQuery] = useState('')
  const task = useLoad(() => call('incidents', { status, offset, limit: 25 }))
  if (!task.value) return <Loading task={task}/>
  const rows = task.value.items.filter(item =>
    [item.service_name, item.description, item.error_code, item.id].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  function move(next: number) {
    void task.execute(() => call('incidents', { status, offset: next, limit: 25 }), page => {
      setOffset(next)
      setQuery('')
      task.replace(page)
    })
  }
  return <>
    <div className="op-tools">
      <label className="query"><Search size={16}/>
        <input type="search" value={query} placeholder={t('searchPage')} aria-label={t('searchPage')}
          onChange={event => setQuery(event.target.value)} />
      </label>
      <Refresh task={task}/>
    </div>
    <Feedback error={task.error}/>
    {query && !rows.length ? <p className="op-empty">{t('noMatches')}</p> : <IncidentRows rows={rows}/>}
    <Pages offset={offset} more={task.value.more} move={move} busy={task.busy}/>
  </>
}

export function IncidentList({ initial }: { initial?: Status }) {
  const { t } = useTranslation()
  const [filter, setFilter] = useState<Status | 'all'>(initial ?? 'all')
  return <>
    <div className="op-tools"><h1>{t('incidents')}</h1><NewIncident/></div>
    <Segments values={['all', ...statuses] as const} value={filter} label={t('status')}
      display={value => t(value)} onChange={setFilter}/>
    <IncidentTable key={filter} status={filter === 'all' ? undefined : filter}/>
  </>
}

function Pages({ offset, more, move, busy }: {
  offset: number; more: boolean; busy: boolean; move: (offset: number) => void
}) {
  const { t } = useTranslation()
  return offset || more ? <div className="op-tools">
    <Button variant="outline" disabled={!offset || busy} onClick={() => move(offset - 25)}>{t('previous')}</Button>
    <span>{t('page')} {offset / 25 + 1}</span>
    <Button variant="outline" disabled={!more || busy} onClick={() => move(offset + 25)}>{t('next')}</Button>
  </div> : null
}

export function RunList({ incidentId }: { incidentId?: string }) {
  const { t } = useTranslation()
  const [offset, setOffset] = useState(0)
  const page = (position: number) => call('runs', { incidentId, offset: position, limit: 25 })
  const task = useLoad(() => page(offset), data => data.items.some(active))
  function move(next: number) {
    void task.execute(() => page(next), result => {
      setOffset(next)
      task.replace(result)
    })
  }
  return <>
    <div className="op-tools">
      {incidentId ? <h2>{t('runs')}</h2> : <h1>{t('runs')}</h1>}
      <Refresh task={task}/>
    </div>
    {!task.value ? <Loading task={task}/> : <>
      <Feedback error={task.error}/>
      <RunRows rows={task.value.items}/>
      <Pages offset={offset} more={task.value.more} busy={task.busy} move={move}/>
    </>}
  </>
}
