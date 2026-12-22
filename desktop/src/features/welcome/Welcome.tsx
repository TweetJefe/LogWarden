import { ArrowUpRight, SlidersHorizontal } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { Button } from '../../shared/ui'
import './welcome.css'

export function Welcome({ onPreferences }: { onPreferences: () => void }) {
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
          <Link className="button solid" to="/demo">{t('explore')} <ArrowUpRight size={19} /></Link>
          <Button variant="outline" onClick={onPreferences}>
            <SlidersHorizontal size={17} />{t('preferences')}
          </Button>
        </div>
      </div>
      <div className="mascot" aria-hidden="true">
        <img src="/logwarden.png" alt="" />
      </div>
    </main>
  )
}
