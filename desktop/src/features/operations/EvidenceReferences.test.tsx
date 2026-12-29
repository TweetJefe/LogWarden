import { createInstance } from 'i18next'
import { I18nextProvider } from 'react-i18next'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { reference, type Data } from './data'
import { EvidenceReferences, SourceDetails } from './EvidenceReferences'
import { enOperations, ruOperations } from './translations'

const sha = 'abcd'.repeat(16)
const deployed = '2026-01-02T12:00:00.123456Z'
const id = 'code:' + sha + ':2:12'
const row = { path: 'src/pool.py', line_number: 12, snippet_id: 2, commit_sha: sha }
const location = {
  path: row.path, start_line: 10, end_line: 16, line_number: 13,
  log_line_numbers: [87, 130, 87], changed_in_deployment: false,
}
const context = {
  commit_sha: sha, status: 'available', deployed_at: deployed,
  locations: [{ ...location, path: 'lib/pool.py' }, location],
}
const revision = { status: 'verified', commit_sha: sha, deployed_at: deployed }
const data: Data = {
  analyzed_lines: 2, agent_metrics: null, errors: [], report: null, final_report: null, fallback_reason: null,
  api_errors: [], git: null, git_revision: revision, code_context: context, verified_code_evidence: [row],
  stack_traces: [{ log_line_number: 87, exception_type: 'TimeoutError' }, { log_line_number: 130 }],
}

async function render(element: React.ReactNode, lng = 'en') {
  const instance = createInstance()
  await instance.init({ lng, resources: { en: { translation: enOperations }, ru: { translation: ruOperations } } })
  return renderToStaticMarkup(<I18nextProvider i18n={instance}>{element}</I18nextProvider>)
}

it('keeps code lines, stack frames and linked log numbers distinct', async () => {
  const link = reference(id, data)
  expect(link.line).toBeUndefined()
  expect(link.source?.logs.map(log => log.line)).toEqual([87, 130])
  const html = await render(<SourceDetails source={link.source!} inspect={() => {}}/>)
  for (const text of ['src/pool.py:12', sha, 'Line 13', 'Unchanged in this deployment', 'log:87', 'log:130', 'TimeoutError']) {
    expect(html).toContain(text)
  }
  expect(html).not.toContain('log:12')
  expect(html).not.toContain('lib/pool.py')
})

it('only enables the verified snippet even for the same file name and line', async () => {
  const html = await render(<EvidenceReferences data={data} inspect={() => {}}
    ids={[id, id, 'code:' + sha + ':1:12', 'code:' + sha + ':2:11', 'log:12']}/>)
  expect(html.match(/aria-expanded="false"/g)).toHaveLength(1)
  expect(html.match(/Source reference unavailable/g)).toHaveLength(2)
  expect(html).toContain('log:12')
  expect(html).not.toContain('lib/pool.py')
})

it('does not label old citations as verified', async () => {
  const html = await render(<EvidenceReferences ids={[id]} data={{ ...data, verified_code_evidence: undefined }}
    inspect={() => {}}/>)
  expect(html).toContain('src/pool.py:12')
  expect(html).not.toContain('<button')
})

it('never navigates to rounded log numbers', () => {
  const unsafe = Number.MAX_SAFE_INTEGER + 1
  const request = { request_id: 'r1', method: 'GET', route: '/api', status_code: 500, line_number: unsafe }
  expect(reference('log:9007199254740993', data).line).toBeUndefined()
  expect(reference('api:r1', { ...data, api_errors: [request] }).line).toBeUndefined()
  expect(reference(id, {
    ...data, code_context: { ...context, locations: [location, { ...location, log_line_numbers: [unsafe] }] },
    stack_traces: [{ log_line_number: unsafe }],
  }).source).toBeUndefined()
})

it('rejects mismatched deployment, location, verification or trace metadata', () => {
  const cases: Partial<Data>[] = [
    { verified_code_evidence: [] }, { verified_code_evidence: [row, row] },
    { verified_code_evidence: [{ ...row, path: 'other/pool.py' }] },
    { git_revision: { ...revision, status: 'unknown' } }, { git_revision: null },
    { git_revision: { ...revision, deployed_at: deployed.replace('456', '457') } },
    { git_revision: { ...revision, commit_sha: 'a'.repeat(64) } },
    { code_context: { ...context, status: 'unavailable' } },
    { stack_traces: [{ log_line_number: 87 }] },
    ...[{ line_number: 17 }, { start_line: 13 }, { end_line: 11 }, { log_line_numbers: [] }].map(change => ({
      code_context: { ...context, locations: [location, { ...location, ...change }] },
    })),
  ]
  for (const change of cases) expect(reference(id, { ...data, ...change })).toEqual({ text: id })
})

it('translates the panel and keeps unknown deployment changes neutral', async () => {
  const source = reference(id, data).source!
  const html = await render(<SourceDetails source={{ ...source, changed: null }} inspect={() => {}}/>, 'ru')
  expect(html).toContain('Ссылка на код проверена')
  expect(html).toContain('Строка 13')
  expect(html).not.toContain('в этом деплое')
  const changed = await render(<SourceDetails source={{ ...source, changed: true }} inspect={() => {}}/>, 'ru')
  expect(changed).toContain('Изменена в этом деплое')
})
