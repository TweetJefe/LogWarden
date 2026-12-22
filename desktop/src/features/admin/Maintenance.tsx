import { useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Dialog } from '../../shared/ui'
import { address, call, ClientError, type Server } from '../../shared/client'
import { Check, Field, PasswordFields, password } from './common'
import type { Job, Operation } from './types'

const actions = ['status', 'install', 'update', 'start', 'stop', 'list', 'create', 'uninstall', 'purge'] as const

export function Maintenance({ server, close }: { server: Server; close: () => void }) {
  const { t } = useTranslation()
  const [job, setJob] = useState<Job | null>(null)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [operation, setOperation] = useState<Operation>('status')
  const [backupId, setBackupId] = useState('')
  const waiting = job?.status === 'confirm' || job?.status === 'admin'
  const running = job?.status === 'running'
  const locked = busy || (!error && (waiting || running))

  function update(value: Job | null) {
    if (value && value.serverId !== server.id) {
      if (['running','confirm','admin'].includes(value.status)) throw new ClientError('otherServer')
      return
    }
    setJob(value)
  }

  async function send(request: () => Promise<Job | null>) {
    setBusy(true)
    setError('')
    try {
      update(await request())
    } catch (reason) {
      setError(reason instanceof ClientError ? reason.message : 'bridge')
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => { void send(() => call('maintenance')) }, [])
  useEffect(() => {
    if (!running || error || busy) return
    const id = setTimeout(() => void send(() => call('maintenance')), 800)
    return () => clearTimeout(id)
  }, [job, running, busy, error])

  useEffect(() => {
    if (!waiting || busy || error) return
    let active = true
    const id = setTimeout(async () => {
      try {
        const view = await call('maintenance')
        if (active) update(view)
      } catch {
        if (active) setError('bridge')
      }
    }, 5000)
    return () => { active = false; clearTimeout(id) }
  }, [job, waiting, busy, error])

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const passphrase = String(form.get('passphrase') ?? '')
    const input = event.currentTarget.elements.namedItem('passphrase') as HTMLInputElement
    input.value = ''
    void send(async () => {
      const view = await call('begin', { server, operation, backupId, passphrase, sudo: form.has('sudo') })
      setOperation('status')
      setBackupId('')
      return view
    })
  }

  function reply(approve: boolean, form?: FormData) {
    if (!job?.token) return
    const token = job.token
    void send(() => call('reply', {
      token, approve, phrase: String(form?.get('phrase') ?? ''),
      credentials: form && job.status === 'admin'
        ? { username: String(form.get('username')), password: password(form) } : undefined,
    }))
  }

  const selected = operation === 'download' || operation === 'restore'
  const danger = ['stop', 'restore', 'uninstall', 'purge'].includes(job?.operation ?? '')
  return <Dialog title={t('maintenance')} locked={Boolean(locked)} onClose={close}>
    <div className="adm-maintenance">
      <div className="destination"><strong>{server.name}</strong><span>{address(server)}</span>
        {server.kind === 'ssh' && <code>{server.install_dir} · API {server.api_port}</code>}
      </div>
      {job && <div className="adm-progress" role="status">
        <strong>{t('jobs.' + job.operation)} · {t('jobs.' + job.status)}</strong>
        {job.total && <progress max={job.total} value={job.done}/>}
        {job.message && <p>{job.message}</p>}
        {job.version && <p>LogWarden {job.version}</p>}
        {job.containers?.map(row => <div key={row.name} className="adm-row">
          <strong>{row.name}</strong><span>{row.state} · {row.health === 'none' ? 'exit ' + row.exit_code : row.health}</span>
        </div>)}
        {job.backups?.length === 0 && <p>{t('emptyList')}</p>}
        {job.backups?.map(item => <div key={item.id} className="adm-row">
          <div><strong>{item.id.slice(-8)} · {item.version}</strong>
            <p>{new Date(item.created_at * 1000).toLocaleString()} · {(item.size / 1048576).toFixed(2)} MiB</p>
          </div>
          {(['download', 'restore'] as const).map(key => (
            <button key={key} className="adm-link" onClick={event => {
              setOperation(key)
              setBackupId(item.id)
              event.currentTarget.closest('dialog')?.querySelector('select')?.focus()
            }}>
              {t('jobs.' + key)}
            </button>
          ))}
        </div>)}
      </div>}
      {error && <div role="alert" className="op-error">{t('errors.' + error, { defaultValue: t('errors.unavailable') })}
        {(running || waiting) && <Button variant="outline" onClick={() => void send(() => call('maintenance'))}>{t('retry')}</Button>}
      </div>}
      {waiting && job && <form className="connection-form op-form" key={job.token}
        onSubmit={event => { event.preventDefault(); reply(true, new FormData(event.currentTarget)) }}>
        {job.status === 'admin' && <>
          <Field label={t('username')} name="username" pattern="[a-z0-9_]{3,64}" maxLength={64}/>
          <PasswordFields/>
        </>}
        {job.phrase && <Field label={t('typePhrase', { phrase: job.phrase })} name="phrase" autoComplete="off"/>}
        <Button type="submit" className={danger ? 'danger' : ''} disabled={busy}>{t('confirm')}</Button>
        <Button variant="outline" disabled={busy} onClick={() => reply(false)}>{t('cancel')}</Button>
      </form>}
      {running && <p>{t('keepOpen')}</p>}
      {!waiting && !running && <form className="connection-form op-form" onSubmit={submit}>
        <label className="field">{t('operation')}
          <select value={operation} onChange={event => setOperation(event.target.value as Operation)}>
            {actions.map(key => <option key={key} value={key}>{t('jobs.' + key)}</option>)}
            {selected && <option value={operation}>{t('jobs.' + operation)} · {backupId.slice(-8)}</option>}
          </select>
        </label>
        <Field label={t('phrase')} name="passphrase" type="password" autoComplete="off" required={false}/>
        {!['install','update'].includes(operation) && <Check label={t('sudo')} name="sudo"/>}
        <p>{t('sshHint')}</p>
        <Button type="submit" disabled={busy || error === 'otherServer'}>{t('reviewOperation')}</Button>
      </form>}
    </div>
  </Dialog>
}
