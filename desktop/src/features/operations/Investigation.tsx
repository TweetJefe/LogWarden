import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowUpRight, FileText, Play } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { call } from '../../shared/client'
import { Button, Dialog } from '../../shared/ui'
import { active, phase, reference, reportFor, type Detail, type GenerationAttempt, type ModelStep } from './data'
import { Badge, Feedback, Loading, Stamp, useDesk, useLoad, useTask } from './shared'
import { Refresh } from './Lists'

function Evidence({ id, line, close }: { id: string; line: number; close: () => void }) {
  const { t } = useTranslation()
  const task = useLoad(() => call('snapshot', { id }))
  const focus = useRef<HTMLDivElement>(null)
  const snapshot = task.value
  useEffect(() => {
    if (snapshot && line) focus.current?.scrollIntoView({ block: 'center' })
  }, [snapshot, line])
  return <Dialog title={t('snapshot')} onClose={close}>
    {!snapshot ? <Loading task={task}/> : <>
      <div className="op-path">{snapshot.source_path}<br/>
        <Stamp value={snapshot.window_start}/> — <Stamp value={snapshot.window_end}/>
      </div>
      {(line ? !snapshot.lines.some(row => row.line_number === line) : !snapshot.lines.length) &&
        <p>{t('noEvidence')}</p>}
      <div className="op-lines">
        {snapshot.lines.map(row => (
          <div key={row.line_number} ref={row.line_number === line ? focus : null}
            data-match={row.line_number === line}>
            <span>{row.line_number}</span><code>{row.raw_line}</code>
          </div>
        ))}
      </div>
    </>}
  </Dialog>
}

function Export({ id, close }: { id: string; close: () => void }) {
  const { t } = useTranslation()
  const [format, setFormat] = useState<'markdown' | 'json'>('markdown')
  const task = useLoad(() => call('exportReport', { id, format }))
  const [copied, setCopied] = useState(false)
  const text = useRef<HTMLTextAreaElement>(null)

  async function copy() {
    text.current?.select()
    try {
      await navigator.clipboard.writeText(text.current!.value)
      setCopied(true)
    } catch {
      setCopied(document.execCommand('copy'))
    }
  }

  return <Dialog title={t('exportReport')} onClose={close}>
    <div className="op-tools">
      {(['markdown', 'json'] as const).map(type => (
        <Button key={type} variant={type === format ? 'solid' : 'outline'} disabled={task.busy}
          onClick={() => void task.execute(() => call('exportReport', { id, format: type }), content => {
            task.replace(content)
            setFormat(type)
            setCopied(false)
          })}>{type === 'json' ? 'JSON' : 'Markdown'}</Button>
      ))}
    </div>
    <Feedback error={task.error}/>
    {task.value && <>
      <textarea className="op-export" readOnly aria-label={t('exportReport')} ref={text} value={task.value}/>
      <Button disabled={task.busy} onClick={copy}>{t(copied ? 'copied' : 'copy')}</Button>
    </>}
  </Dialog>
}

export function GenerationHistory({ attempts, failed, fallback, steps = [] }: {
  attempts: GenerationAttempt[]; failed: boolean; fallback?: string | null; steps?: ModelStep[]
}) {
  const { t } = useTranslation()
  return <>
    {steps.filter(step => step.fallback_trigger === 'http_429' && step.status === 'completed' && step.model_name)
      .map(step => <div key={step.stage} className="op-fallback" role="status">
        <strong>{t('analysts.' + step.stage)} · {t('switchedAfter429')}</strong>
        <span>{step.model_name}</span>
      </div>)}
    {fallback && <div className="op-fallback" role="status">
      <strong>{t('fallback')}</strong>
      <span>{t('fallbackReasons.' + fallback, { defaultValue: fallback.replaceAll('_', ' ') })}</span>
    </div>}
    {attempts.length > 0 && <details className="op-section" open={failed || !!fallback}>
      <summary>{t('generationHistory')} · {attempts.length}</summary>
      {attempts.map(attempt => {
        const info = attempt.diagnostics
        const model = steps.find(step => step.stage === attempt.stage && step.fallback_index === attempt.fallback_index)?.model_name
        const key = [attempt.stage, attempt.fallback_index, attempt.http_attempt].join('/')
        return <div key={key} className="op-attempt">
          <strong>{t('analysts.' + attempt.stage)} · {t('attemptNumber', { number: attempt.http_attempt })}
            {attempt.fallback_index > 0 && ' · ' + t('backupNumber', { number: attempt.fallback_index })}
          </strong>
          <span>{info?.http_status === 429 ? t('rateLimited')
            : info ? t('outcomes.' + info.outcome) : t('finishReasons.' + attempt.finish_reason)}
            {info?.http_status && ' · HTTP ' + info.http_status}
          </span>
          <div className="op-meta">
            {model && <span>{model}</span>}
            {info?.input_tokens != null && <span>{t('attemptInput')} · {info.input_tokens}</span>}
            {info?.http_status ? <span>{t('noUsage')}</span>
              : <span>{t('attemptOutput')} · {info?.output_tokens ?? '—'} / {attempt.max_tokens}</span>}
            {info?.reasoning_tokens != null && <span>{t('reasoningSubset')} · {info.reasoning_tokens}</span>}
          </div>
        </div>
      })}
    </details>}
  </>
}

function Results({ run, inspect }: { run: Detail; inspect: (line: number) => void }) {
  const { t } = useTranslation()
  const [exporting, setExporting] = useState(false)
  const data = run.result
  if (!data) return <p>{t('noReport')}</p>
  const report = reportFor(data)
  return <>
    <div className="op-tools">
      <h2>{t('results')}</h2>
      <Button variant="outline" onClick={() => inspect(0)}>{t('snapshot')}</Button>
      {data.final_report && <Button variant="outline" onClick={() => setExporting(true)}>
        <FileText size={16}/>{t('exportReport')}
      </Button>}
    </div>
    <div className="op-meta">
      <span>{t('analyzed')} · {data.analyzed_lines}</span>
      <span>{t('errorLines')} · {data.errors.length}</span>
      {data.agent_metrics && <span>{t('duration')} · {data.agent_metrics.duration_ms} ms</span>}
      {data.agent_metrics?.cost && <span>{t('credits')} · {data.agent_metrics.cost.credits}</span>}
    </div>
    <GenerationHistory steps={data.agent_metrics?.steps} attempts={data.generation_attempts ?? []} failed={run.status === 'failed'} fallback={data.fallback_reason}/>
    {report?.assessment === 'insufficient_evidence' && <p>{t('insufficient')}</p>}
    {report?.sections.map(section => (
      <article key={section.source} className="op-section">
        <div className="op-tools">
          <h2>{t('analysts.' + section.source)}</h2>
          <Badge state={section.status}/>
        </div>
        <p>{section.summary}</p>
        {section.findings.map((finding, i) => <div key={i} className="op-finding">
          <span className="micro">{t('confidence')} · {t(finding.confidence)}</span>
          <p>{finding.explanation}</p>
          <div className="op-references">
            {finding.evidence_ids.map((id, index) => {
              const ref = reference(id, data)
              const line = ref.line
              return line ? <button key={index} onClick={() => inspect(line)}>{ref.text}<ArrowUpRight size={14}/></button>
                : <code key={index}>{ref.text}</code>
            })}
          </div>
        </div>)}
      </article>
    ))}
    {report && report.next_steps.length > 0 && <article className="op-section">
      <h2>{t('nextSteps')}</h2>
      <ol>{report.next_steps.map((step, i) => <li key={i}>{step}</li>)}</ol>
    </article>}
    {data.errors.length > 0 && <details className="op-section" open={!report && run.status !== 'failed'}>
      <summary>{t('errorLines')} · {data.errors.length}</summary>
      {data.errors.map(row => <button className="op-line" key={row.line_number} onClick={() => inspect(row.line_number)}>
        <code>#{row.line_number} · {row.level}</code> {row.message}
      </button>)}
    </details>}
    {!report && !data.errors.length && <p>{t('noReport')}</p>}
    {exporting && <Export id={run.id} close={() => setExporting(false)}/>}
  </>
}

export function Investigation({ id }: { id: string }) {
  const { t } = useTranslation()
  const { go, back } = useDesk()
  const task = useLoad(() => call('run', { id }), active)
  const start = useTask()
  const [line, setLine] = useState<number>()
  const run = task.value
  return <>
    <div className="op-tools">
      <button onClick={back}><ArrowLeft size={16}/>{t('goBack')}</button>
      <span className="micro">{t('investigation')} · {id.slice(-8)}</span>
      <Refresh task={task}/>
    </div>
    {!run ? <Loading task={task}/> : <>
      <div className="op-tools"><h1>{run.model_name}</h1><Badge state={phase(run)}/></div>
      <div className="op-meta">
        <span>{run.model_provider}</span>
        {run.local_only && <span>{t('localModels')}</span>}
        <Stamp value={run.created_at}/>
        <button onClick={() => go({ view: 'incident', id: run.incident_id })}>
          {t('incident')} · {run.incident_id.slice(-8)}<ArrowUpRight size={15}/>
        </button>
      </div>
      <Feedback error={task.error} retry={task.reload}/>
      {phase(run) === 'pending' && <>
        <p>{t(run.model_provider === 'local' ? 'localHint' : run.local_only ? 'localModels' : 'externalHint')}</p>
        <div className="op-tools">
          <Button disabled={start.busy || task.busy} onClick={() => void start.execute(
            () => call('startRun', { id }),
            queued => {
              if (queued.status === 'completed') void task.reload()
              else task.replace({ ...queued, result: null })
            },
          )}><Play size={16}/>{t('startRun')}</Button>
        </div>
        <Feedback error={start.error} retry={task.reload}/>
      </>}
      {active(run) && <p role="status">{t('polling')}</p>}
      {run.error_message && <p role="alert" className="op-error">{run.error_message}</p>}
      {(run.status === 'completed' || (run.status === 'failed' && run.result)) && <Results run={run} inspect={setLine}/>}
      {line !== undefined && <Evidence id={run.id} line={line} close={() => setLine(undefined)}/>}
    </>}
  </>
}
