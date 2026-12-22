import { useState } from 'react'
import { ArrowLeft, ChevronRight, Search } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { call } from '../../shared/client'
import { Button, Segments } from '../../shared/ui'
import { Stamp, useDesk, Feedback, useTask } from '../operations/shared'
import { Add, Field, Form, Listing, PasswordFields, password, text, type Close } from './common'
import type { Login, Member } from './types'

function PasswordForm({ member, close }: { member?: Member; close: Close }) {
  const { t } = useTranslation()
  return <Form title={t(member ? 'resetPassword' : 'changePassword')} close={close} submit={form => {
    const data = { current_password: String(form.get('current')), new_password: password(form) }
    return member ? call('resetPassword', { id: member.id, data }) : call('password', { data })
  }}>
    <p>{member ? t('resetHint', { name: member.username }) : t('passwordHint')}</p>
    <Field name="current" type="password" autoComplete="current-password" label={t('currentPassword')} maxLength={128}/>
    <PasswordFields/>
  </Form>
}

function Sessions({ userId, logout }: { userId?: string; logout?: () => void }) {
  const { t } = useTranslation()
  const [target, setTarget] = useState<Login | 'all'>()
  return <Listing title={t('sessions')} load={offset => userId
    ? call('userSessions', { id: userId, offset }) : call('sessions', { offset })}
    action={reload => <>
      <Button variant="outline" onClick={() => setTarget('all')}>{t('revokeAll')}</Button>
      {target && <Form title={t(target === 'all' ? 'revokeAll' : 'revoke')} action={t('confirm')} danger
        close={saved => {
          setTarget(undefined)
          if (saved && !userId && (target === 'all' || target.is_current)) logout?.()
          else if (saved) reload()
        }}
        submit={() => {
          const data = target === 'all' ? { all: true } as const : { session: target }
          return userId ? call('revokeUser', { ...data, id: userId }) : call('revoke', data)
        }}>
        <p>{t(target === 'all' ? 'allSessionsHint' : 'sessionHint')}</p>
      </Form>}
    </>}>
    {rows => rows.map(row => <div className="adm-row" key={row.id}>
      <div><strong>{row.id.slice(-8)} {row.is_current && ' · ' + t('currentSession')}</strong>
        <p>{t('created')} · <Stamp value={row.created_at}/> · {t('expires')} · <Stamp value={row.expires_at}/></p>
      </div>
      <Button variant="outline" onClick={() => setTarget(row)}>{t('revoke')}</Button>
    </div>)}
  </Listing>
}

export function AccountSettings({ logout }: { logout: () => void }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return <>
    <div className="op-tools">
      <h2>{t('security')}</h2>
      <Button variant="outline" onClick={() => setOpen(true)}>{t('changePassword')}</Button>
    </div>
    {open && <PasswordForm close={saved => { setOpen(false); if (saved) logout() }}/>}
    <Sessions logout={logout}/>
  </>
}

function MemberPage({ initial, back }: { initial: Member; back: () => void }) {
  const { t } = useTranslation()
  const [member, setMember] = useState(initial)
  const [action, setAction] = useState<'rename' | 'setRole' | 'activate' | 'disable' | 'resetPassword'>()
  const [notice, setNotice] = useState('')
  const { id } = member
  const close: Close = saved => { setAction(undefined); if (saved) setNotice(t('saved')) }
  const actions = ['rename', 'setRole', 'resetPassword', member.is_active ? 'disable' : 'activate'] as const
  return <>
    <div className="op-tools"><button onClick={back}><ArrowLeft size={16}/>{t('team')}</button></div>
    <h1>{member.username}</h1>
    <div className="op-meta">{t(member.role)} · {t(member.is_active ? 'enabled' : 'disabled')}</div>
    <div className="op-tools">
      {actions.map(key => <Button variant="outline" key={key} onClick={() => { setAction(key); setNotice('') }}>{t(key)}</Button>)}
    </div>
    {notice && <p role="status">{notice}</p>}
    {action === 'resetPassword' ? <PasswordForm member={member} close={close}/> : action &&
      <Form title={t(action)} close={close} danger={action === 'disable'} action={t('confirm')} submit={async form => {
        if (action === 'rename') setMember(await call('renameUser', { id, data: { username: text(form, 'username') } }))
        else if (action === 'setRole') setMember(await call('setRole', { id, data: { role: text(form, 'role') } }))
        else setMember(await call('setActive', { id, data: { is_active: action === 'activate' } }))
      }}>
        <strong>{member.username}</strong>
        {action === 'rename' && <Field label={t('username')} name="username" pattern="[a-z0-9_]{3,64}" defaultValue={member.username}/>}
        {action === 'setRole' && <label className="field">{t('role')}
          <select name="role" defaultValue={member.role}>
            {['viewer','engineer','admin'].map(key => <option value={key} key={key}>{t(key)}</option>)}
          </select>
        </label>}
        {action === 'disable' && <p>{t('disableHint')}</p>}
      </Form>}
    <Sessions key={member.updated_at + notice} userId={id}/>
  </>
}

export function Team({ current }: { current: string }) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<'members' | 'audit'>('members')
  const [member, setMember] = useState<Member>()
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  if (member) return <MemberPage initial={member} back={() => setMember(undefined)}/>
  return <>
    <div className="op-tools"><h1>{t('team')}</h1></div>
    <Segments values={['members','audit'] as const} value={tab} onChange={setTab} display={key => t(key)} label={t('team')}/>
    {tab === 'members' ? <>
      <form className="op-tools" onSubmit={event => {
        event.preventDefault()
        setSearch(text(new FormData(event.currentTarget), 'search'))
      }}>
        <label className="query"><Search size={16}/>
          <input key={search} type="search" name="search" maxLength={64} defaultValue={search} aria-label={t('username')} placeholder={t('username')}
            onChange={event => { if (!event.target.value) setSearch('') }}/>
        </label>
        <Button type="submit" variant="outline">{t('find')}</Button>
      </form>
      <Listing key={search} title={t('members')} load={offset => call('users', { offset, search })}
        action={reload => <>
          <Add label={t('addUser')} open={() => setOpen(true)}/>
          {open && <Form title={t('addUser')} close={saved => {
            setOpen(false)
            if (saved) { setSearch(''); reload() }
          }} submit={form => call('createUser', { data: { username: text(form, 'username'), password: password(form) } })}>
            <p>{t('viewerHint')}</p>
            <Field label={t('username')} name="username" pattern="[a-z0-9_]{3,64}" maxLength={64}/>
            <PasswordFields/>
          </Form>}
        </>}>
        {rows => rows.map(user => <button key={user.id} className="adm-row" disabled={user.id === current}
          onClick={() => setMember(user)}>
          <div><strong>{user.username} {user.id === current && ' · ' + t('you')}</strong>
            <p>{user.last_login_at ? <Stamp value={user.last_login_at}/> : t('never')}</p></div>
          <span>{t(user.role)}</span><span>{t(user.is_active ? 'enabled' : 'disabled')}</span>
          {user.id !== current && <ChevronRight size={16}/>}
        </button>)}
      </Listing>
    </> : <Listing title={t('audit')} load={offset => call('audit', { offset })}>
      {rows => rows.map(event => <div key={event.id} className="adm-row">
        <div><strong>{t(event.action.replace('.', '_'))}</strong>
          <p>{event.actor_id?.slice(-8) ?? 'CLI'} → {event.target_user_id.slice(-8)}</p>
          <small>{Object.entries(event.details).filter(([, value]) => value != null).map(([, value]) => String(value)).join(' · ')}</small>
        </div>
        <Stamp value={event.created_at}/>
      </div>)}
    </Listing>}
  </>
}

export function Notifications() {
  const { t } = useTranslation()
  const { go, canManage } = useDesk()
  const [unread, setUnread] = useState(false)
  const task = useTask()
  return <>
    <div className="op-tools"><h1>{t('notifications')}</h1></div>
    <label className="adm-check"><input type="checkbox" checked={unread} onChange={event => setUnread(event.target.checked)}/>{t('unread')}</label>
    <Feedback error={task.error}/>
    <Listing key={String(unread)} title={t('inbox')} load={offset => call('notifications', { offset, unread })}>
      {(rows, reload) => rows.map(row => <div key={row.id} className="adm-row">
        <div><strong>{t(row.kind.replace('.', '_'))}</strong>
          <p>{row.service_name} <Stamp value={row.created_at}/></p>
          {row.budget && <p>{row.budget.period} · {row.budget.used} / {row.budget.limit}</p>}
        </div>
        {row.investigation_id && canManage ?
          <button className="adm-link" onClick={() => go({ view: 'run', id: row.investigation_id! })}>{t('investigation')}</button>
          : row.incident_id && <button className="adm-link" onClick={() => go({ view: 'incident', id: row.incident_id! })}>{t('incident')}</button>}
        {!row.read_at && <Button disabled={task.busy} variant="outline" onClick={() => void task.execute(
          () => call('markRead', { data: { ids: [row.id] } }), reload,
        )}>{t('markRead')}</Button>}
      </div>)}
    </Listing>
  </>
}
