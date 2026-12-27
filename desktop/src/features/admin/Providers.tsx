import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Dialog, Segments } from '../../shared/ui'
import { call } from '../../shared/client'
import { Feedback, Loading, useLoad, useTask } from '../operations/shared'
import { Refresh } from '../operations/Lists'
import { Add, changes, Check, Edit, Field, Form, numeric, Remove, text, type Close } from './common'
import type { Model, Provider } from './types'

export function providerChanges(form: FormData, item?: Provider) {
  const type = text(form, 'type')
  const values = {
    name: text(form, 'name'), provider_type: type,
    base_url: type === 'openrouter' ? null : text(form, 'url'),
    output_mode: type === 'openai-compatible' ? text(form, 'mode') : null,
    is_default: form.has('default'), is_enabled: form.has('enabled'),
    max_http_attempts_per_run: numeric(form, 'requests'),
    max_input_bytes_per_run: numeric(form, 'bytes'),
    max_output_tokens_per_run: numeric(form, 'tokens'),
    max_cost_per_run: text(form, 'cost') || null,
  }
  const key = text(form, 'key')
  const secret = form.has('clear') ? { api_key: null } : key ? { api_key: key } : {}
  return { ...changes(item, values), ...secret }
}

function ProviderForm({ item, close }: { item?: Provider; close: Close }) {
  const { t } = useTranslation()
  const [type, setType] = useState(item?.provider_type ?? 'openrouter')
  const [clear, setClear] = useState(false)
  const router = type === 'openrouter'
  return <Form title={t(item ? 'editConnection' : 'addConnection')} close={close} submit={async form => {
    const data = providerChanges(form, item)
    if (Object.keys(data).length) await call('saveProvider', { id: item?.id, data })
  }}>
    <Field name="name" label={t('nameConnection')} maxLength={100} defaultValue={item?.name}/>
    {item ? <input type="hidden" name="type" value={type}/> :
      <label className="field">{t('provider')}
        <select name="type" value={type} onChange={event => setType(event.target.value)}>
          {['openrouter', 'ollama', 'openai-compatible'].map(key => <option key={key} value={key}>{t('modes.' + key)}</option>)}
        </select>
      </label>}
    {!router && <Field key={type} label={t('baseUrl')} name="url" type="url" maxLength={2048}
      defaultValue={item?.base_url ?? (type === 'ollama' ? 'http://127.0.0.1:11434' : '')}/>}
    {type === 'openai-compatible' && <label className="field">{t('outputMode')}
      <select name="mode" defaultValue={item?.output_mode ?? 'native'}>
        {['native','tool','prompted'].map(mode => <option key={mode}>{mode}</option>)}
      </select>
    </label>}
    {!clear && <Field name="key" type="password" autoComplete="new-password" label={t('apiKey')}
      required={false} placeholder={item?.has_api_key ? t('keepKey') : ''}/>}
    {item?.has_api_key && <label className="adm-check">
      <input type="checkbox" name="clear" checked={clear} onChange={event => setClear(event.target.checked)}/>{t('clearKey')}
    </label>}
    <Check name="enabled" label={t('enabled')} checked={item?.is_enabled ?? true}/>
    <Check name="default" label={t('defaultConnection')} checked={item?.is_default}/>
    <strong>{t('limits')}</strong>
    <div className="pair">
      <Field name="requests" label={t('attempts')} type="number" min={1} required={false} defaultValue={item?.max_http_attempts_per_run ?? ''}/>
      <Field name="bytes" label={t('bytes')} type="number" min={1} required={false} defaultValue={item?.max_input_bytes_per_run ?? ''}/>
      <Field name="tokens" label={t('tokens')} type="number" min={1} required={false} defaultValue={item?.max_output_tokens_per_run ?? ''}/>
      {router && <Field name="cost" label={t('creditLimit')} type="number" step="any" min={0} required={false} defaultValue={item?.max_cost_per_run ?? ''}/>}
    </div>
    <p>{t('limitHint')}</p>
  </Form>
}

export function profileChanges(form: FormData, providerId: string, item?: Model) {
  const previous = item?.free_fallback_models ?? []
  const selected = form.getAll('fallback').map(String).filter(Boolean)
  const changed = selected.length !== previous.length || selected.some((name, i) => name !== previous[i])
  return changes(item, {
    ...(changed ? { free_fallback_models: selected } : {}),
    provider_id: providerId, name: text(form, 'name'), model_name: text(form, 'model'),
    is_enabled: form.has('enabled'), temperature: numeric(form, 'temp'), max_output_tokens: numeric(form, 'tokens'),
    timeout_seconds: numeric(form, 'timeout'),
  })
}

const freeGemma = 'google/gemma-4-31b-it:free'

function isFree(name: string) {
  return name === 'openrouter/free' || /^[a-zA-Z0-9_~.-]+\/[a-zA-Z0-9_.-]+:free$/.test(name)
}

export function freeOptions(primary: string, names: string[]) {
  return [...new Set(names)].filter(name => isFree(name) && name !== primary)
}

export function selectFallback(selected: string[], index: number, name: string) {
  const next = [...selected]
  const other = selected.indexOf(name)
  if (other !== -1) next[other] = selected[index] ?? ''
  next[index] = name
  return next.filter(Boolean)
}

function ModelForm({ providers, profiles, item, close }: {
  providers: Provider[]; profiles: Model[]; item?: Model; close: Close
}) {
  const { t } = useTranslation()
  const [id, setId] = useState(item?.provider_id ?? '')
  const catalog = useTask()
  const [models, setModels] = useState<string[]>([])
  const [model, setModel] = useState(item?.model_name ?? '')
  const [fallbacks, setFallbacks] = useState(item?.free_fallback_models ?? [])
  const selected = fallbacks.filter(name => name !== model.trim())
  const choices = freeOptions(model.trim(), [
    ...profiles.filter(p => p.provider_id === id && p.is_enabled).map(p => p.model_name),
    ...models, ...fallbacks, 'openrouter/free',
  ])
  const router = providers.some(provider => provider.id === id && provider.provider_type === 'openrouter')
  const [status, setStatus] = useState('')
  return <Form title={t(item ? 'editProfile' : 'addProfile')} close={close} submit={async form => {
    const data = profileChanges(form, id, item)
    if (Object.keys(data).length) await call('saveProfile', { id: item?.id, data })
  }}>
    <Field name="name" label={t('profile')} maxLength={100} defaultValue={item?.name}/>
    <label className="field">{t('provider')}
      <select required disabled={catalog.busy} value={id} onChange={event => {
        setId(event.target.value)
        setModel(event.target.value === item?.provider_id ? item.model_name : '')
        setFallbacks(event.target.value === item?.provider_id ? item.free_fallback_models ?? [] : [])
        setModels([])
        setStatus('')
      }}>
        <option value="">{t('selectProvider')}</option>
        {providers.map(row => <option key={row.id} value={row.id}>{row.name} · {row.provider_type}</option>)}
      </select>
    </label>
    <Button variant="outline" disabled={!id || catalog.busy} onClick={() => void catalog.execute(
      () => call('catalog', { id }), result => {
        setModels(result.models.map(row => row.id))
        setStatus(result.status === 'ok' ? t('modelsFound', { count: result.models.length }) : t('connection.' + result.status))
      })}>{t('loadModels')}</Button>
    <Feedback error={catalog.error}/>
    {status && <p role="status">{status}</p>}
    <Field name="model" label={t('modelId')} list="available-models" value={model} onChange={event => setModel(event.target.value)}/>
    {router && model.trim() === 'openrouter/free' && <p>{t('dynamicRouterHint')}</p>}
    {router && model.trim() === freeGemma && <p>{t('gemmaHint')}</p>}
    {router && model.trim() !== freeGemma && models.includes(freeGemma) &&
      <Button variant="outline" onClick={() => setModel(freeGemma)}>{t('pickFreeGemma')}</Button>}
    {router && isFree(model.trim()) && <div className="free-models">
      <strong>{t('freeModels')}</strong>
      <p>{t('freeModelsHint')}</p>
      {[...selected, ''].slice(0, 3).map((name, i) => <label key={i} className="field">
        {t('freePriority', { number: i + 1 })}
        <select name="fallback" value={name} onChange={event => setFallbacks(selectFallback(selected, i, event.target.value))}>
          <option value="">{t(name ? 'removeFreeModel' : 'addFreeModel')}</option>
          {choices.filter(x => name || !selected.includes(x)).map(x => <option key={x}>{x}</option>)}
        </select>
      </label>)}
    </div>}
    <datalist id="available-models">{models.map(model => <option key={model} value={model}/>)}</datalist>
    <div className="pair">
      <Field name="temp" label={t('temperature')} type="number" min={0} max={2} step="any" required={false} defaultValue={item?.temperature ?? ''}/>
      <Field name="tokens" label={t('tokens')} type="number" min={1} required={false} defaultValue={item?.max_output_tokens ?? ''}/>
    </div>
    <Field name="timeout" label={t('agentTimeout')} type="number" min={1} max={3600} step={1}
      required={false} defaultValue={item?.timeout_seconds ?? ''} placeholder={t('serverDefault')}/>
    <p>{t('agentTimeoutHint')}</p>
    <Check label={t('enabled')} name="enabled" checked={item?.is_enabled ?? true}/>
  </Form>
}

function Usage({ period }: { period: string }) {
  const { t } = useTranslation()
  const task = useLoad(() => call('usage', { period }))
  if (!task.value) return <Loading task={task}/>
  const { totals, by_model } = task.value
  return <>
    <div className="op-tools"><h2>{t('usage')} · UTC</h2><Refresh task={task}/></div>
    <Feedback error={task.error}/>
    <div className="adm-stats">
      <span>{t('runs')}<strong>{totals.investigations}</strong></span>
      <span>{t('attempts')}<strong>{totals.http_attempts}</strong></span>
      <span>{t('credits')}<strong>{totals.reported_credits ?? '—'}</strong></span>
    </div>
    <p>{t('priced')} · {totals.priced_attempts} / {totals.http_attempts} · {t('blocked')} · {totals.blocked_steps}</p>
    {by_model.map(row => <div key={row.model_provider + '/' + row.model_name} className="adm-row">
      <div><strong>{row.model_name}</strong><p>{row.model_provider}</p></div>
      <span>{t('inOut')} · {row.input_tokens ?? '—'} / {row.output_tokens ?? '—'}</span>
      <span>{t('credits')} · {row.reported_credits ?? '—'}</span>
    </div>)}
  </>
}

function Connections() {
  const { t } = useTranslation()
  const task = useLoad(async () => ({ providers: await call('providers'), models: await call('modelProfiles') }))
  const check = useTask()
  const [test, setTest] = useState<{ name: string; status: string; latency: number | null }>()
  const [provider, setProvider] = useState<Provider | 'new'>()
  const [model, setModel] = useState<Model | 'new'>()
  function close(saved?: boolean) {
    setProvider(undefined)
    setModel(undefined)
    if (saved) void task.reload()
  }
  if (!task.value) return <Loading task={task}/>
  const { providers, models } = task.value
  return <>
    <div className="op-tools">
      <h2>{t('connections')}</h2><Refresh task={task}/><Add label={t('addConnection')} open={() => setProvider('new')}/>
    </div>
    <Feedback error={task.error}/><Feedback error={check.error}/>
    {!providers.length && <p className="op-empty">{t('noConnections')}</p>}
    {providers.map(row => <div className="adm-row" key={row.id}>
      <div><strong>{row.name} {row.is_default && ' · ' + t('defaultLabel')}</strong>
        <p>{t('modes.' + row.provider_type)} · {row.has_api_key ? t('keyPresent') : t('noKey')} · {t(row.is_enabled ? 'enabled' : 'disabled')}</p>
      </div>
      <Button variant="outline" disabled={check.busy} onClick={() => void check.execute(
        () => call('checkProvider', { id: row.id }), result => setTest({ name: row.name, status: result.status, latency: result.latency_ms }),
      )}>{t('check')}</Button>
      <Edit name={row.name} open={() => setProvider(row)}/>
      <Remove name={row.name} remove={() => call('deleteProvider', { id: row.id })} reload={task.reload}/>
    </div>)}
    <div className="op-tools"><h2>{t('modelProfiles')}</h2>
      {providers.length > 0 && <Add label={t('addProfile')} open={() => setModel('new')}/>}
    </div>
    {!models.length && <p className="op-empty">{t('noProfiles')}</p>}
    {models.map(row => <div className="adm-row" key={row.id}>
      <div><strong>{row.name}</strong><p>
        {providers.find(p => p.id === row.provider_id)?.name} · {row.model_name}
        {row.timeout_seconds && ' · ' + t('timeoutValue', { seconds: row.timeout_seconds })}
      </p>
        {!!row.free_fallback_models?.length && <p>HTTP 429 → {row.free_fallback_models.join(' → ')}</p>}
      </div>
      <span>{t(row.is_enabled && row.provider_enabled ? 'enabled' : 'disabled')}</span>
      <Edit name={row.name} open={() => setModel(row)}/>
      <Remove name={row.name} remove={() => call('deleteProfile', { id: row.id })} reload={task.reload}/>
    </div>)}
    {test && <Dialog title={test.name} onClose={() => setTest(undefined)}>
      <p>{t('connection.' + test.status)} {test.latency !== null && ' · ' + test.latency + ' ms'}</p>
    </Dialog>}
    {provider && <ProviderForm item={provider === 'new' ? undefined : provider} close={close}/>}
    {model && <ModelForm profiles={models} providers={providers} item={model === 'new' ? undefined : model} close={close}/>}
  </>
}

export function Providers() {
  const { t } = useTranslation()
  const [tab, setTab] = useState<'connections' | 'usage'>('connections')
  const [period, setPeriod] = useState('month')
  return <>
    <div className="op-tools"><h1>{t('providers')}</h1></div>
    <div className="op-tools">
      <Segments values={['connections', 'usage'] as const} value={tab} onChange={setTab} display={key => t(key)} label={t('providers')}/>
      {tab === 'usage' && <select className="adm-select" value={period} aria-label={t('period')} onChange={e => setPeriod(e.target.value)}>
        {['today','7d','month'].map(key => <option key={key} value={key}>{t(key)}</option>)}
      </select>}
    </div>
    {tab === 'connections' ? <Connections/> : <Usage key={period} period={period}/>}
  </>
}
