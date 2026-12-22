import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Activity, Bell, Cpu, Users, CircleUserRound, LayoutDashboard, ListFilter, LogOut, ScanSearch, Server as ServerIcon } from 'lucide-react'
import type { Session } from '../../shared/client'
import { DeskContext, type Screen } from './shared'
import { Dashboard, IncidentList, RunList } from './Lists'
import { IncidentPage } from './Incident'
import { Investigation } from './Investigation'
import { Monitoring } from '../admin/Monitoring'
import { Providers } from '../admin/Providers'
import { AccountSettings, Notifications, Team } from '../admin/Team'
import './operations.css'
import '../admin/admin.css'

type Props = {
  session: Session; account: ReactNode; logout: () => void; fail: (reason: unknown) => void
}

export function Console({ session, account, logout, fail }: Props) {
  const { t } = useTranslation()
  const [history, setHistory] = useState<Screen[]>([{ view: 'dashboard' }])
  const screen = history[history.length - 1]!
  const section = screen.view === 'incident' ? 'incidents' : screen.view === 'run' ? 'runs' : screen.view
  const canManage = session.user.role === 'engineer' || session.user.role === 'admin'
  const admin = session.user.role === 'admin'
  function go(next: Screen) {
    setHistory(items => [...items.slice(-12), next])
    window.scrollTo(0, 0)
  }
  function back() {
    setHistory(items => items.length > 1 ? items.slice(0, -1) : items)
    window.scrollTo(0, 0)
  }
  return (
    <DeskContext.Provider value={{ canManage, go, back, fail }}>
      <div className="workspace ops">
        <aside>
          <div className="op-host"><ServerIcon size={18}/><strong>{session.server.name}</strong></div>
          <nav>
            {([['dashboard', LayoutDashboard], ['incidents', ListFilter], ['runs', ScanSearch],
              ['notifications', Bell], ['monitoring', Activity], ['providers', Cpu], ['team', Users],
              ['account', CircleUserRound]] as const).filter(([view]) => {
                if (view === 'monitoring') return canManage
                if (view === 'team' || view === 'providers') return admin
                return true
              }).map(([view, Icon]) => (
              <button key={view} aria-current={section === view ? 'page' : undefined}
                onClick={() => { setHistory([{ view }]); window.scrollTo(0, 0) }}><Icon size={17}/>{t(view)}</button>
            ))}
          </nav>
          <div className="op-user">
            <strong>{session.user.username}</strong><span>{t(session.user.role)}</span>
            <button onClick={logout}><LogOut size={16}/>{t('signOut')}</button>
          </div>
        </aside>
        <section key={JSON.stringify(screen)}>
          {screen.view === 'dashboard' && <Dashboard />}
          {screen.view === 'incidents' && <IncidentList initial={screen.status} />}
          {screen.view === 'runs' && <RunList />}
          {screen.view === 'incident' && <IncidentPage id={screen.id} />}
          {screen.view === 'run' && canManage && <Investigation id={screen.id} />}
          {screen.view === 'monitoring' && canManage && <Monitoring admin={admin}/>}
          {screen.view === 'providers' && admin && <Providers/>}
          {screen.view === 'team' && admin && <Team current={session.user.id}/>}
          {screen.view === 'notifications' && <Notifications/>}
          {screen.view === 'account' && <>{account}<AccountSettings logout={logout}/></>}
        </section>
      </div>
    </DeskContext.Provider>
  )
}
