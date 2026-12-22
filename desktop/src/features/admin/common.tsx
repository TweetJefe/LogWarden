import { useState, type FormEvent, type InputHTMLAttributes, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { Button, Dialog } from '../../shared/ui'
import { ClientError } from '../../shared/client'
import { Feedback, Loading, useLoad, useTask } from '../operations/shared'
import { Refresh } from '../operations/Lists'
import type { Page } from '../operations/data'

export type Close = (saved?: boolean) => void

export function text(form: FormData, key: string) {
  return String(form.get(key) ?? '').trim()
}

export function numeric(form: FormData, key: string) {
  const value = text(form, key)
  return value ? Number(value) : null
}

export function changes<T extends object>(before: Partial<T> | undefined, values: T): Partial<T> {
  if (!before) return values
  const diff: Partial<T> = {}
  for (const key in values) {
    if (before[key] !== values[key]) diff[key] = values[key]
  }
  return diff
}

export function Field({ label, ...props }: { label: string } & InputHTMLAttributes<HTMLInputElement>) {
  return <label className="field">{label}<input required {...props}/></label>
}

export function Check({ label, name, checked }: { label: string; name: string; checked?: boolean }) {
  return <label className="adm-check"><input type="checkbox" name={name} defaultChecked={checked}/>{label}</label>
}

export function Form({ title, children, submit, close, action, danger }: {
  title: string; children: ReactNode; submit: (form: FormData) => Promise<unknown>
  close: Close; action?: string; danger?: boolean
}) {
  const { t } = useTranslation()
  const task = useTask()
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    void task.execute(() => submit(form), () => close(true))
  }
  return <Dialog title={title} locked={task.busy} onClose={() => close()}>
    <form className="connection-form op-form" onSubmit={save} autoComplete="off">
      <fieldset disabled={task.busy} className="connection-form">{children}</fieldset>
      <Feedback error={task.error}/>
      <Button type="submit" className={danger ? 'danger' : ''} disabled={task.busy}>
        {task.busy ? t('working') : action ?? t('save')}
      </Button>
    </form>
  </Dialog>
}

export function Remove({ name, remove, reload }: {
  name: string; remove: () => Promise<unknown>; reload: () => void
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return <>
    <Button variant="icon" aria-label={t('delete') + ' ' + name} onClick={() => setOpen(true)}><Trash2 size={16}/></Button>
    {open && <Form title={t('delete')} action={t('delete')} danger submit={remove}
      close={saved => { setOpen(false); if (saved) reload() }}>
      <p>{t('deleteHint', { name })}</p>
    </Form>}
  </>
}

export function Edit({ name, open }: { name: string; open: () => void }) {
  const { t } = useTranslation()
  return <Button variant="icon" aria-label={t('edit') + ' ' + name} onClick={open}><Pencil size={16}/></Button>
}

export function Add({ label, open }: { label: string; open: () => void }) {
  return <Button onClick={open}><Plus size={16}/>{label}</Button>
}

export function Listing<T>({ load, title, action, children }: {
  load: (offset: number) => Promise<Page<T>>; title: string; action?: (reload: () => void) => ReactNode
  children: (rows: T[], reload: () => void) => ReactNode
}) {
  const { t } = useTranslation()
  const [offset, setOffset] = useState(0)
  const task = useLoad(() => load(offset))
  function move(next: number) {
    void task.execute(() => load(next), page => { setOffset(next); task.replace(page) })
  }
  if (!task.value) return <Loading task={task}/>
  const reload = () => move(offset)
  const rows = task.value.items
  return <>
    <div className="op-tools"><h2>{title}</h2><Refresh task={task}/>{action?.(reload)}</div>
    <Feedback error={task.error}/>
    {rows.length ? children(rows, reload) : <p className="op-empty">{t('emptyList')}</p>}
    {(offset > 0 || task.value.more) && <div className="op-tools">
      <Button variant="outline" disabled={!offset || task.busy} onClick={() => move(offset - 25)}>{t('previous')}</Button>
      <span>{t('page')} {offset / 25 + 1}</span>
      <Button variant="outline" disabled={!task.value.more || task.busy} onClick={() => move(offset + 25)}>{t('next')}</Button>
    </div>}
  </>
}

export function password(form: FormData) {
  const value = String(form.get('password'))
  if (value !== form.get('repeat')) throw new ClientError('mismatch')
  return value
}

export function PasswordFields() {
  const { t } = useTranslation()
  return <>
    <Field type="password" autoComplete="new-password" label={t('newPassword')} name="password" minLength={15} maxLength={128}/>
    <Field type="password" autoComplete="new-password" label={t('repeat')} name="repeat" minLength={15} maxLength={128}/>
  </>
}
