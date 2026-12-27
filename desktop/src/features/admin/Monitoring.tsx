import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, ChevronRight } from 'lucide-react'
import { call, ClientError } from '../../shared/client'
import { Segments } from '../../shared/ui'
import { Feedback, Loading, Stamp, useDesk, useLoad } from '../operations/shared'
import { Refresh } from '../operations/Lists'
import { Add, changes, Check, Edit, Field, Form, Listing, numeric, Remove, text, type Close } from './common'
import type { Rule, Service } from './types'
import { availableProfiles, selectedSource, sourceFields } from './automaticModel'

function ServiceForm({ item, close }: { item?: Service; close: Close }) {
  const { t } = useTranslation()
  const profiles = useLoad(() => call('modelProfiles'))
  const [selection, setSelection] = useState(() => selectedSource(item))
  const options = availableProfiles(profiles.value ?? [])
  const missing = selection && selection !== 'legacy' && !options.some(profile => profile.id === selection)
  async function submit(form: FormData) {
    const data = changes(item, {
      name: text(form, 'name'), environment: text(form, 'environment'), log_path: text(form, 'path'),
      description: text(form, 'description'), is_monitoring_enabled: form.has('enabled'),
      auto_investigation: form.has('automatic'), ...sourceFields(selection, item),
    })
    if (Object.keys(data).length) await call('saveService', { id: item?.id, data })
  }
  return <Form title={t(item ? 'editService' : 'addService')} close={close} submit={submit}>
    <Field label={t('service')} name="name" defaultValue={item?.name} maxLength={100} pattern="[a-zA-Z0-9][a-zA-Z0-9._\-]*"/>
    <label className="field">{t('environment')}
      <select name="environment" defaultValue={item?.environment}>
        {['production','staging','development'].map(env => <option key={env} value={env}>{t(env)}</option>)}
      </select>
    </label>
    <Field label={t('logPath')} name="path" defaultValue={item?.log_path} maxLength={1024} placeholder="payments/app.jsonl"/>
    <label className="field">{t('description')}<textarea name="description" rows={2} maxLength={2000} defaultValue={item?.description}/></label>
    <Check label={t('enableMonitor')} name="enabled" checked={item?.is_monitoring_enabled}/>
    <Check label={t('autoRun')} name="automatic" checked={item?.auto_investigation}/>
    <label className="field">{t('autoModel')}
      <select name="autoProfile" value={selection} onChange={event => setSelection(event.target.value)}>
        <option value="">{t('autoLocal')}</option>
        {item?.auto_openrouter_model && <option value="legacy">
          {t('autoLegacy', { model: item.auto_openrouter_model })}
        </option>}
        {missing && <option value={selection} disabled>
          {t(profiles.busy ? 'reading' : 'autoUnavailable')}
        </option>}
        {options.map(profile => <option key={profile.id} value={profile.id}>
          {profile.name} · {profile.provider_type} / {profile.model_name}
          {!!profile.free_fallback_models?.length && ' → ' + profile.free_fallback_models.join(' → ')}
          {profile.max_output_tokens && ' · ' + t('autoTokens', { count: profile.max_output_tokens })}
          {profile.timeout_seconds && ' · ' + t('timeoutValue', { seconds: profile.timeout_seconds })}
        </option>)}
      </select>
    </label>
    <Feedback error={profiles.error} retry={profiles.reload}/>
    {profiles.value && !options.length && <p>{t('noProfiles')}</p>}
    {selection && <p>{t(selection === 'legacy' ? 'autoLegacyHint' : 'autoHint')}</p>}
  </Form>
}

function RuleForm({ serviceId, rule, close }: { serviceId: string; rule?: Rule; close: Close }) {
  const { t } = useTranslation()
  async function submit(form: FormData) {
    const level = text(form, 'level') || null
    const status_code = numeric(form, 'code')
    if (!level && !status_code) throw new ClientError('filterRequired')
    const data = changes(rule, {
      name: text(form, 'name'), level, status_code, threshold: Number(form.get('threshold')),
      window_seconds: Number(form.get('window')), dedup_window_seconds: Number(form.get('dedup')),
      is_enabled: form.has('enabled'),
    })
    if (Object.keys(data).length) await call('saveRule', { id: rule?.id, serviceId, data })
  }
  return <Form title={t(rule ? 'editRule' : 'addRule')} close={close} submit={submit}>
    <Field label={t('ruleName')} name="name" defaultValue={rule?.name} maxLength={100}/>
    <div className="pair">
      <label className="field">{t('level')}
        <select name="level" defaultValue={rule ? rule.level ?? '' : 'ERROR'}>
          <option value="">{t('all')}</option>
          {['DEBUG','INFO','WARNING','ERROR','CRITICAL'].map(level => <option key={level}>{level}</option>)}
        </select>
      </label>
      <Field label={t('code')} name="code" type="number" min={400} max={599} required={false} defaultValue={rule?.status_code ?? ''}/>
    </div>
    <div className="pair">
      <Field label={t('threshold')} name="threshold" type="number" min={1} max={10000} defaultValue={rule?.threshold ?? 5}/>
      <Field label={t('window')} name="window" type="number" min={1} max={86400} defaultValue={rule?.window_seconds ?? 60}/>
    </div>
    <Field label={t('dedup')} name="dedup" type="number" min={0} max={86400} defaultValue={rule?.dedup_window_seconds ?? 300}/>
    <Check label={t('enabled')} name="enabled" checked={rule?.is_enabled ?? true}/>
  </Form>
}

function Rules({ id, admin }: { id: string; admin: boolean }) {
  const { t } = useTranslation()
  const [edit, setEdit] = useState<Rule | 'new'>()
  return <Listing title={t('rules')} load={offset => call('rules', { id, offset })}
    action={reload => admin && <>
      <Add label={t('addRule')} open={() => setEdit('new')}/>
      {edit && <RuleForm serviceId={id} rule={edit === 'new' ? undefined : edit}
        close={saved => { setEdit(undefined); if (saved) reload() }}/>}
    </>}>
    {(rows, reload) => rows.map(rule => <div className="adm-row" key={rule.id}>
      <div><strong>{rule.name}</strong>
        <p>{[rule.level, rule.status_code, rule.threshold + ' / ' + rule.window_seconds + ' s'].filter(Boolean).join(' · ')}</p>
      </div>
      <span>{t(rule.is_enabled ? 'enabled' : 'disabled')}</span>
      {admin && <>
        <Edit name={rule.name} open={() => setEdit(rule)}/>
        <Remove name={rule.name} remove={() => call('deleteRule', { id: rule.id, serviceId: id })} reload={reload}/>
      </>}
    </div>)}
  </Listing>
}

function ServiceDetail({ service, admin, back }: { service: Service; admin: boolean; back: () => void }) {
  const { t } = useTranslation()
  const { go } = useDesk()
  const { id } = service
  const task = useLoad(() => call('monitor', { id }))
  const [tab, setTab] = useState<'rules' | 'detections'>('rules')
  const status = task.value
  return <>
    <div className="op-tools"><button onClick={back}><ArrowLeft size={16}/>{t('monitoring')}</button><Refresh task={task}/></div>
    <div className="op-tools"><h1>{service.name}</h1><span>{t(service.environment)}</span></div>
    <p>{service.description}</p>
    <div className="op-meta"><code>{service.log_path}</code>
      {status?.last_checked_at && <span>{t('checkedAt')} · <Stamp value={status.last_checked_at}/></span>}
    </div>
    {!status ? <Loading task={task}/> : <>
      <Feedback error={task.error}/>
      <div className="adm-stats">
        <span>{t('read')}<strong>{status.entries_read}</strong></span>
        <span>{t('invalid')}<strong>{status.invalid_lines}</strong></span>
        <span>{t('offset')}<strong>{status.byte_offset}</strong></span>
      </div>
      {status.last_error && <div role="alert" className="op-error">{status.last_error}</div>}
    </>}
    <Segments values={['rules', 'detections'] as const} value={tab} onChange={setTab} display={key => t(key)} label={t('monitoring')}/>
    {tab === 'rules' ? <Rules id={id} admin={admin}/> : <Listing title={t('detections')} load={offset => call('groups', { id, offset })}>
      {rows => rows.map(group => <div className="adm-row" key={group.group_id}>
        <div><strong>{group.rule_name}</strong><p><Stamp value={group.last_seen_at}/></p></div>
        <span>{t('eventCount', { count: group.occurrence_count })}</span>
        {group.incident_id && <button className="adm-link" onClick={() => go({ view: 'incident', id: group.incident_id! })}>
          {t('incident')}<ChevronRight size={16}/>
        </button>}
      </div>)}
    </Listing>}
  </>
}

export function Monitoring({ admin }: { admin: boolean }) {
  const { t } = useTranslation()
  const [edit, setEdit] = useState<Service | 'new'>()
  const [selected, setSelected] = useState<Service>()
  if (selected) return <ServiceDetail service={selected} admin={admin} back={() => setSelected(undefined)}/>
  return <>
    <h1>{t('monitoring')}</h1>
    <Listing title={t('services')} load={offset => call('services', { offset })}
      action={reload => admin && <>
        <Add label={t('addService')} open={() => setEdit('new')}/>
        {edit && <ServiceForm item={edit === 'new' ? undefined : edit}
          close={saved => { setEdit(undefined); if (saved) reload() }}/>}
      </>}>
      {(rows, reload) => rows.map(item => <div className="adm-row" key={item.id}>
        <button className="adm-title" onClick={() => setSelected(item)}>
          <strong>{item.name} · {t(item.environment)}</strong><small>{item.log_path}</small>
        </button>
        <span className="op-badge" data-status={item.is_monitoring_enabled ? 'completed' : ''}>
          {t(item.is_monitoring_enabled ? 'enabled' : 'disabled')}
        </span>
        {admin && <>
          <Edit name={item.name} open={() => setEdit(item)}/>
          <Remove name={item.name} remove={() => call('deleteService', { id: item.id })} reload={reload}/>
        </>}
        <button onClick={() => setSelected(item)} aria-label={t('monitoring') + ' ' + item.name}><ChevronRight size={16}/></button>
      </div>)}
    </Listing>
  </>
}
