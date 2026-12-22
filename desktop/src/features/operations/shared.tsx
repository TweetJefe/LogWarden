import { createContext, useContext, useEffect, useEffectEvent, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ClientError } from '../../shared/client'
import { Button } from '../../shared/ui'
import type { Status } from './data'

export type Screen = { view: 'dashboard' | 'runs' | 'account' | 'monitoring' | 'providers' | 'team' | 'notifications' }
  | { view: 'incidents'; status?: Status }
  | { view: 'incident' | 'run'; id: string }

type Desk = {
  go: (next: Screen) => void; back: () => void; fail: (reason: unknown) => void
  canManage: boolean
}
export const DeskContext = createContext<Desk | null>(null)

export function useDesk() {
  const desk = useContext(DeskContext)
  if (!desk) throw new Error('Missing workspace')
  return desk
}

export function useTask() {
  const { fail } = useDesk()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])

  async function execute<T>(job: () => Promise<T>, done: (value: T) => void) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const value = await job()
      if (alive.current) done(value)
    } catch (reason) {
      const code = reason instanceof ClientError ? reason.message : 'bridge'
      if (code === 'expired' || code === 'bridge') fail(reason)
      else if (alive.current) setError(code)
    } finally {
      pending.current = false
      if (alive.current) setBusy(false)
    }
  }
  return { busy, error, execute }
}

export function useLoad<T>(job: () => Promise<T>, poll?: (value: T) => boolean) {
  const task = useTask()
  const [value, setValue] = useState<T>()
  const reload = () => task.execute(job, setValue)
  const load = useEffectEvent(reload)
  const live = value !== undefined && poll?.(value) && !task.error && !task.busy

  useEffect(() => { void load() }, [])
  useEffect(() => {
    if (!live) return
    const refresh = () => { if (!document.hidden) void load() }
    const timer = setInterval(refresh, 4000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [live])

  return { ...task, value, reload, replace: setValue }
}

export function Feedback({ error, retry }: { error: string; retry?: () => void }) {
  const { t } = useTranslation()
  if (!error) return null
  return <div role="alert" className="op-tools op-error">
    {t('errors.' + error, { defaultValue: t('errors.unavailable') })}
    {retry && <Button variant="outline" onClick={retry}>{t('retry')}</Button>}
  </div>
}

export function Loading({ task }: { task: { error: string; reload: () => void } }) {
  const { t } = useTranslation()
  return task.error ? <Feedback error={task.error} retry={task.reload} /> : <p role="status">{t('reading')}</p>
}

export function Badge({ state }: { state: string }) {
  const { t } = useTranslation()
  return <span className="op-badge" data-status={state}>{t(state)}</span>
}

export function Stamp({ value }: { value: string }) {
  const { i18n } = useTranslation()
  return <time dateTime={value}>{new Date(value).toLocaleString(i18n.language, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })}</time>
}
