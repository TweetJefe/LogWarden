import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Plus, ScanSearch } from 'lucide-react'
import { call } from '../../shared/client'
import { Button, Dialog } from '../../shared/ui'
import { Feedback, useDesk, useLoad, useTask } from './shared'
import type { Incident, RunDraft } from './data'

export function NewIncident() {
  const { t } = useTranslation()
  const { go, canManage } = useDesk()
  const [open, setOpen] = useState(false)
  if (!canManage) return null
  return <>
    <Button onClick={() => setOpen(true)}><Plus size={16}/>{t('newIncident')}</Button>
    {open && <IncidentForm close={() => setOpen(false)} created={id => go({ view: 'incident', id })}/>}
  </>
}

function IncidentForm({ close, created }: { close: () => void; created: (id: string) => void }) {
  const { t } = useTranslation()
  const task = useTask()
  const services = useLoad(() => call('serviceOptions'))
  const [serviceId, setServiceId] = useState('')
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const data = {
      ...(serviceId ? { service_id: serviceId } : { service_name: String(form.get('service')).trim() }),
      description: String(form.get('description')).trim(),
      error_code: Number(form.get('code')),
    }
    void task.execute(() => call('createIncident', { data }), item => created(item.id))
  }
  return <Dialog title={t('newIncident')} locked={task.busy} onClose={close}>
    <form className="connection-form op-form" onSubmit={save}>
      {services.value && services.value.length > 0 && <label className="field">{t('registeredService')}
        <select name="serviceId" value={serviceId} onChange={event => setServiceId(event.target.value)}>
          <option value="">{t('useName')}</option>
          {services.value.map(service => <option key={service.id} value={service.id}>
            {service.name} · {service.environment}
          </option>)}
        </select>
      </label>}
      <Feedback error={services.error} retry={services.reload}/>
      {!serviceId && <label className="field">{t('service')}
        <input name="service" required maxLength={100} placeholder="payments"/>
      </label>}
      <label className="field">{t('code')}<input name="code" type="number" min={400} max={599} defaultValue={500} required/></label>
      <label className="field">{t('description')}<textarea name="description" rows={4} maxLength={2000} required/></label>
      <Feedback error={task.error}/>
      <Button type="submit" disabled={task.busy}>{t('createIncident')}</Button>
    </form>
  </Dialog>
}

const modes = ['local', 'profile', 'openrouter', 'ollama', 'openai-compatible'] as const

export function NewRun({ incident, close }: { incident: Incident; close: () => void }) {
  const { t } = useTranslation()
  const { go } = useDesk()
  const [provider, setProvider] = useState('local')
  const [profile, setProfile] = useState('')
  const profiles = useLoad(() => call('profiles'))
  const task = useTask()
  const selected = profiles.value?.find(item => item.id === profile)
  const remote = (provider === 'profile' ? selected?.provider_type : provider) === 'openrouter'
  const local = provider === 'local'

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const options = { incident_id: incident.id, local_only: local || form.has('localOnly') }
    const data: RunDraft = provider === 'profile'
      ? { ...options, model_profile_id: profile }
      : { ...options, model_provider: provider, model_name: local ? 'log-errors' : String(form.get('model')).trim() }
    void task.execute(() => call('createRun', { data }), run => go({ view: 'run', id: run.id }))
  }
  return <Dialog title={t('newRun')} locked={task.busy} onClose={close}>
    <form className="connection-form op-form" onSubmit={save}>
      <strong>{incident.service_name} · {incident.id.slice(-8)}</strong>
      <label className="field">{t('analysisMode')}
        <select value={provider} onChange={event => setProvider(event.target.value)} name="provider">
          {modes.map(mode => <option value={mode} key={mode}>{t('modes.' + mode)}</option>)}
        </select>
      </label>
      {provider === 'profile' && <>
        <label className="field">{t('profile')}
          <select required name="profile" value={profile} onChange={event => setProfile(event.target.value)}>
            <option value="">{t('selectProfile')}</option>
            {profiles.value?.map(row => <option key={row.id} value={row.id}>
              {row.name} · {row.provider_type} / {row.model_name}
            </option>)}
          </select>
        </label>
        {!!selected?.free_fallback_models?.length && <p>HTTP 429 → {selected.free_fallback_models.join(' → ')}</p>}
        {profiles.value?.length === 0 && <p>{t('noProfiles')}</p>}
        <Feedback error={profiles.error} retry={profiles.reload}/>
      </>}
      {!local && provider !== 'profile' &&
        <label className="field">{t('modelId')}<input key={provider} name="model" required/></label>}
      {!local && !remote && <label className="flex items-center gap-2">
        <input type="checkbox" name="localOnly" defaultChecked/>{t('localModels')}
      </label>}
      <p>{t(local ? 'localHint' : 'modelHint')}</p>
      <Feedback error={task.error}/>
      <Button type="submit" disabled={task.busy}><ScanSearch size={16}/>{t('createRun')}</Button>
    </form>
  </Dialog>
}
