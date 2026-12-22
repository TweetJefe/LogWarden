import { useEffect, useState, type FormEvent, type InputHTMLAttributes } from 'react'
import { ArrowLeft, ArrowUpRight, Check, Globe, Wrench, Pencil, Plus, RefreshCw, Server as ServerIcon, Trash2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { Button, Dialog, Segments } from '../../shared/ui'
import { call, address, ClientError, type Draft, type Server, type Session } from '../../shared/client'
import { Maintenance } from '../admin/Maintenance'
import { Console } from '../operations/Console'
import './servers.css'

type Panel = { view: 'edit'; server?: Server } | { view: 'login' | 'remove' | 'maintenance'; server: Server }
type Run = (action: () => Promise<void>) => Promise<void>

function Field({ label, ...props }: { label: string } & InputHTMLAttributes<HTMLInputElement>) {
  return <label className="field">{label}<input required {...props} /></label>
}

function EditServer({ server, save }: { server?: Server; save: (server: Draft) => void }) {
  const { t } = useTranslation()
  const [kind, setKind] = useState<Draft['kind']>(server?.kind ?? 'direct')
  const ssh = server?.kind === 'ssh' ? server : undefined

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const field = (name: string) => String(form.get(name)).trim()
    const name = field('name')
    save(kind === 'direct' ? { kind, name, address: field('address') } : {
      kind, name, api_port: Number(field('apiPort')), install_dir: field('installDir'), private_key: field('key'),
      server: { host: field('host'), username: field('sshUser'), port: Number(field('port')) },
    })
  }

  return (
    <form className="connection-form" autoComplete="off" onSubmit={submit}>
      {!server && <Segments label={t('connect')} values={['direct', 'ssh'] as const}
        value={kind} onChange={setKind} display={key => t(key)} />}
      <Field label={t('name')} name="name" defaultValue={server?.name} maxLength={80} placeholder="Production" />
      {kind === 'direct' ? (
        <>
          <Field label={t('address')} name="address" type="url" maxLength={1024}
            defaultValue={server?.kind === 'direct' ? server.address : 'http://127.0.0.1:8000'} />
          <p>{t('urlHint')}</p>
        </>
      ) : (
        <>
          <div className="pair">
            <Field label={t('host')} name="host" defaultValue={ssh?.server.host} placeholder="example.org" />
            <Field label={t('sshUser')} name="sshUser" defaultValue={ssh?.server.username} placeholder="deploy" />
          </div>
          <div className="pair">
            <Field label={t('sshPort')} name="port" type="number" min={1} max={65535} defaultValue={ssh?.server.port ?? 22} />
            <Field label={t('apiPort')} name="apiPort" type="number" min={1} max={65535} defaultValue={ssh?.api_port ?? 8000} />
          </div>
          <Field label={t('installDir')} name="installDir" defaultValue={ssh?.install_dir ?? '/opt/logwarden'} />
          <Field label={t('keyPath')} name="key" defaultValue={ssh?.private_key ?? '~/.ssh/id_ed25519'} />
          <p>{t('keyHint')}</p>
        </>
      )}
      <Button type="submit">{t('saveServer')}</Button>
    </form>
  )
}

function Login({ server, run, connected }: { server: Server; run: Run; connected: (session: Session) => void }) {
  const { t } = useTranslation()
  const [verified, setVerified] = useState(false)
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const check = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'check'
    const form = new FormData(event.currentTarget)
    const passphrase = String(form.get('passphrase') ?? '')
    setVerified(false)
    void run(async () => {
      if (check) {
        await call('check', { server, passphrase })
        setVerified(true)
      } else {
        const credentials = { username: String(form.get('username')).trim(), password: String(form.get('password')) }
        connected(await call('login', { server, passphrase, credentials }))
      }
    })
  }
  return (
    <form className="connection-form" onSubmit={submit} autoComplete="off">
      <div className="destination"><strong>{server.name}</strong><span>{address(server)}</span></div>
      {server.kind === 'ssh' && (
        <Field label={t('phrase')} name="passphrase" type="password" required={false} autoComplete="off" />
      )}
      <p>{t('loginHint')}</p>
      <Field label={t('username')} name="username" autoComplete="username" pattern="[a-z0-9_]{3,64}" maxLength={64} />
      <Field label={t('password')} name="password" type="password" autoComplete="current-password" />
      <Button type="submit">{t('signIn')} <ArrowUpRight size={17} /></Button>
      <Button type="submit" variant="outline" formNoValidate value="check">{t('check')}</Button>
      {verified && <p role="status" className="flex items-center gap-2"><Check size={18} /> {t('checked')}</p>}
    </form>
  )
}

function Account({ session, refresh, offline }: {
  session: Session; refresh: () => void; offline: boolean
}) {
  const { t, i18n } = useTranslation()
  const { user, server } = session
  return (
    <section className="account">
      <div className="account-top">
        <span className={offline ? 'micro' : 'micro online'}>{t(offline ? 'offline' : 'connected')}</span>
      </div>
      <h1>{server.name}</h1>
      <p>{address(server)}</p>
      <dl>
        <div><dt>{t('account')}</dt><dd>{user.username}</dd></div>
        <div><dt>{t('role')}</dt><dd>{t(user.role)}</dd></div>
        <div><dt>{t('lastLogin')}</dt><dd>{user.last_login_at
          ? new Date(user.last_login_at).toLocaleString(i18n.language) : '—'}</dd></div>
      </dl>
      <Button variant="outline" onClick={refresh}><RefreshCw size={16} /> {t('refresh')}</Button>
    </section>
  )
}

export function Servers({ setConnected }: { setConnected: (connected: boolean) => void }) {
  const { t } = useTranslation()
  const [session, setSession] = useState<Session | null>(null)
  const [servers, setServers] = useState<Server[]>([])
  const [panel, setPanel] = useState<Panel>()
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [loaded, setLoaded] = useState(false)

  function open(panel?: Panel) {
    setError('')
    setPanel(panel)
  }

  async function handleFailure(reason: unknown) {
    const code = reason instanceof ClientError ? reason.message : 'bridge'
    setError(code)
    if (code === 'expired' || code === 'bridge') {
      setSession(null)
      setPanel(undefined)
      setLoaded(false)
      if (code === 'expired') {
        try {
          setServers(await call('servers'))
          setLoaded(true)
        } catch {
          setError('bridge')
        }
      }
    }
  }

  async function run(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (reason) {
      await handleFailure(reason)
    } finally {
      setBusy(false)
    }
  }

  async function load() {
    const current = await call('session')
    if (current) {
      setSession(current)
      setLoaded(true)
      setSession(await call('refresh'))
    } else {
      setServers(await call('servers'))
      setLoaded(true)
    }
  }

  useEffect(() => { void run(load) }, [])
  useEffect(() => {
    setConnected(Boolean(session))
    return () => setConnected(false)
  }, [setConnected, session])

  useEffect(() => {
    if (!session || busy || error) return
    const refresh = () => {
      if (!document.hidden) void run(async () => setSession(await call('refresh')))
    }
    const id = setInterval(refresh, 60000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      clearInterval(id)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [session, busy, error])

  function signOut() {
    void run(async () => {
      try {
        await call('logout')
      } catch {
        setError('offlineSignOut')
      }
      setSession(null)
      setLoaded(false)
      await load()
    })
  }

  const feedback = error
    ? <p className="feedback" role="alert">{error === 'offlineSignOut' ? t(error)
        : t('errors.' + error, { defaultValue: t('errors.unavailable') })}</p>
    : busy && <p className="progress" role="status">{t('loading')}</p>
  const add = <Button onClick={() => open({ view: 'edit' })}><Plus size={17} />{t('addServer')}</Button>

  return (
    <main className={session ? 'servers signed-in' : 'servers'}>
      <fieldset disabled={busy}>
        {session ? (
          <Console key={session.user.id + session.user.role + session.server.id}
            session={session} logout={signOut} fail={handleFailure}
            account={<Account session={session} offline={Boolean(error)}
              refresh={() => void run(async () => setSession(await call('refresh')))} />} />
        ) : (
          <>
            <Link to="/" className="return-link"><ArrowLeft size={16} />{t('back')}</Link>
            <div className="server-heading">
              <h1>{t('myServers')}</h1>
              {loaded && servers.length > 0 && add}
            </div>
            {loaded && servers.length === 0 && (
              <div className="first-server">
                <ServerIcon size={34} />
                <h2>{t('emptyServers')}</h2>
                <p>{t('emptyHelp')}</p>
                {add}
              </div>
            )}
            {loaded && servers.map(server => (
              <div className="server-row" key={server.id}>
                {server.kind === 'ssh' ? <ServerIcon size={22} /> : <Globe size={22} />}
                <div className="destination"><strong>{server.name}</strong><span>{address(server)}</span></div>
                <span className="micro">{t(server.kind)}</span>
                {server.kind === 'ssh' && <Button variant="icon" aria-label={t('maintenance') + ' ' + server.name}
                  title={t('maintenance')} onClick={() => open({ view: 'maintenance', server })}><Wrench size={17}/></Button>}
                <Button variant="icon" aria-label={t('editServer') + ' ' + server.name}
                  onClick={() => open({ view: 'edit', server })}><Pencil size={16} /></Button>
                <Button variant="icon" aria-label={t('removeServer') + ' ' + server.name}
                  onClick={() => open({ view: 'remove', server })}><Trash2 size={16} /></Button>
                <Button variant="outline" onClick={() => open({ view: 'login', server })}>
                  {t('connect')}<ArrowUpRight size={16} />
                </Button>
              </div>
            ))}
          </>
        )}
      </fieldset>
      {!panel && feedback}
      {!loaded && !busy && <Button variant="outline" onClick={() => void run(load)}>{t('retry')}</Button>}

      {panel?.view === 'maintenance' && <Maintenance server={panel.server} close={() => open()}/>}
      {panel && panel.view !== 'maintenance' && (
        <Dialog title={t(panel.view === 'edit' ? (panel.server ? 'editServer' : 'newServer')
          : panel.view === 'login' ? 'signIn' : 'removeServer')} onClose={() => open()} locked={busy}>
          <fieldset disabled={busy}>
            {panel.view === 'edit' && <EditServer server={panel.server} save={server => void run(async () => {
              const saved = await call('save', { server, previous: panel.server })
              setServers(await call('servers'))
              open({ view: 'login', server: saved })
            })} />}
            {panel.view === 'login' && <Login server={panel.server} run={run}
              connected={current => { setSession(current); open() }} />}
            {panel.view === 'remove' && (
              <div className="connection-form">
                <p>{t('removeHint', { name: panel.server.name })}</p>
                <Button onClick={() => void run(async () => {
                  await call('remove', { server: panel.server })
                  setServers(await call('servers'))
                  open()
                })}>{t('removeServer')}</Button>
                <Button variant="outline" onClick={() => open()}>{t('cancel')}</Button>
              </div>
            )}
          </fieldset>
          {feedback}
        </Dialog>
      )}
    </main>
  )
}
