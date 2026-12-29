import { useId, useState } from 'react'
import { ArrowUpRight, ChevronDown, CircleCheck, FileCode2, GitCommitHorizontal } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { reference, type Data, type SourceLink } from './data'
import { Stamp } from './shared'

type Inspect = (line: number) => void

export function SourceDetails({ source, inspect }: { source: SourceLink; inspect: Inspect }) {
  const { t } = useTranslation()
  const { path, line, frame, sha, deployed, changed, logs } = source
  return <div className="op-source">
    <div className="op-verified"><CircleCheck size={15}/>{t('verifiedCitation')}</div>
    <div className="op-source-path"><FileCode2 size={17}/><code>{path}:{line}</code></div>
    <dl>
      <dt>{t('sourceRevision')}</dt>
      <dd><GitCommitHorizontal size={16}/><code>{sha}</code></dd>
      <dt>{t('sourceDeployment')}</dt>
      <dd><Stamp value={deployed}/></dd>
      <dt>{t('stackFrame')}</dt>
      <dd>
        <code>{t('sourceLine', { number: frame })}</code>
        {changed != null && <span>{t(changed ? 'frameChanged' : 'frameUnchanged')}</span>}
      </dd>
    </dl>
    <div className="op-source-logs">
      <h3>{t('relatedLogs')} · {logs.length}</h3>
      <div className="op-references">
        {logs.map(log => <button key={log.line} type="button" onClick={() => inspect(log.line)}>
          log:{log.line}{log.exception && <span>{log.exception}</span>}<ArrowUpRight size={14}/>
        </button>)}
      </div>
    </div>
  </div>
}

export function EvidenceReferences({ ids, data, inspect }: { ids: string[]; data: Data; inspect: Inspect }) {
  const { t } = useTranslation()
  const panel = useId()
  const [selected, setSelected] = useState<string>()
  const links = [...new Set(ids)].map(id => ({ id, ...reference(id, data) }))
  const source = links.find(link => link.id === selected)?.source
  return <>
    <div className="op-references">
      {links.map(({ id, text, line, source }) => {
        if (source) return <button key={id} type="button" className="op-source-toggle"
          aria-expanded={selected === id} aria-controls={panel}
          onClick={() => setSelected(selected === id ? undefined : id)}>
          <FileCode2 size={14}/><span>{text}</span><ChevronDown size={14}/>
        </button>
        if (line) return <button key={id} type="button" onClick={() => inspect(line)}>{text}<ArrowUpRight size={14}/></button>
        return <code key={id}>{id.startsWith('code:') && text === id ? t('sourceUnavailable') : text}</code>
      })}
    </div>
    <div id={panel} hidden={!source}>
      {source && <SourceDetails source={source} inspect={inspect}/>}
    </div>
  </>
}
