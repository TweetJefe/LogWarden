import { ArrowUpRight } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import './welcome.css'

export function Welcome() {
  const { t } = useTranslation()
  return (
    <main className="welcome">
      <div className="introduction">
        <div className="eyebrow micro">
          <span className="stripes" aria-hidden="true" />{t('tagline')}
        </div>
        <h1 aria-label="LogWarden"><img src="/logwarden.png" alt="LogWarden" /></h1>
        <p>{t('intro')}</p>
        <div className="welcome-actions">
          <Link className="button solid" to="/servers">{t('myServers')} <ArrowUpRight size={19} /></Link>
          <Link className="button outline" to="/demo">{t('explore')}</Link>
        </div>
      </div>
      <div className="mascot" aria-hidden="true">
        <img src="/logwarden.png" alt="" />
      </div>
    </main>
  )
}
