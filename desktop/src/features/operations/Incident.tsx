import { useState } from 'react'
import { ArrowLeft, ScanSearch } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { call } from '../../shared/client'
import { Button } from '../../shared/ui'
import { transitions } from './data'
import { NewRun } from './forms'
import { Refresh, RunList } from './Lists'
import { Badge, Feedback, Loading, Stamp, useDesk, useLoad } from './shared'

export function IncidentPage({ id }: { id: string }) {
  const { t } = useTranslation()
  const { back, canManage } = useDesk()
  const task = useLoad(() => call('incident', { id }))
  const [showForm, setShowForm] = useState(false)
  const item = task.value
  return <>
    <div className="op-tools">
      <button onClick={back}><ArrowLeft size={16}/>{t('goBack')}</button>
      <span className="micro">{t('incident')} · {id.slice(-8)}</span>
      <Refresh task={task}/>
    </div>
    {!item ? <Loading task={task}/> : <>
      <div className="op-tools">
        <h1>{item.service_name}</h1>
        <Badge state={item.status}/>
      </div>
      <p className="op-copy">{item.description}</p>
      <div className="op-meta">
        {item.error_code && <strong>HTTP {item.error_code}</strong>}
        <span>{t('count')} · {item.occurrence_count}</span>
        <span>{t(item.source)}</span>
        <span>{t('created')} · <Stamp value={item.created_at}/></span>
        {item.last_seen_at && <span>{t('lastSeen')} · <Stamp value={item.last_seen_at}/></span>}
      </div>
      <Feedback error={task.error} retry={task.reload}/>
      {canManage && <div className="op-tools">
        <Button disabled={task.busy} onClick={() => setShowForm(true)}><ScanSearch size={17}/>{t('investigate')}</Button>
        {transitions[item.status].map(status => (
          <Button variant="outline" key={status} disabled={task.busy}
            onClick={() => void task.execute(() => call('changeStatus', { id, status }), task.replace)}>
            {t('change.' + status)}
          </Button>
        ))}
      </div>}
      <RunList incidentId={id}/>
      {showForm && <NewRun incident={item} close={() => setShowForm(false)}/>}
    </>}
  </>
}
