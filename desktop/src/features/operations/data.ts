export const statuses = ['open', 'acknowledged', 'resolved'] as const
export type Status = typeof statuses[number]
export const transitions: Record<Status, Status[]> = {
  open: ['acknowledged', 'resolved'], acknowledged: ['resolved'], resolved: ['open'],
}
export type IncidentDraft = { error_code: number; description: string } & (
  | { service_id: string }
  | { service_name: string }
)
export type Incident = {
  service_name: string; description: string
  id: string; status: Status; error_code: number | null; occurrence_count: number
  created_at: string; last_seen_at: string | null; source: 'manual' | 'automatic'
}
export type Run = {
  id: string; incident_id: string; status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  model_provider: string; model_name: string; local_only: boolean; created_at: string
  queued_at: string | null; finished_at: string | null; error_message: string | null
}
export type Profile = {
  id: string; name: string; model_name: string; provider_type: string; free_fallback_models?: string[]
}
export type RunDraft = { incident_id: string; local_only: boolean } & (
  | { model_profile_id: string }
  | { model_provider: string; model_name: string }
)
type Finding = { explanation: string; confidence: 'low' | 'medium' | 'high'; evidence_ids: string[] }
type Section = { source: string; status: string; summary: string; findings: Finding[] }
type Report = { assessment: string; sections: Section[]; next_steps: string[] }
export type GenerationAttempt = {
  stage: string; fallback_index: number; http_attempt: number; max_tokens: number
  finish_reason: 'stop' | 'length' | 'tool_call' | 'content_filter' | 'error' | 'unknown'
  diagnostics?: {
    http_status?: number | null
    outcome: 'parsed' | 'invalid_format' | 'truncated' | 'filtered' | 'provider_error'
    input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null
  } | null
}

export type ModelStep = {
  stage: string; fallback_index: number; fallback_trigger?: string | null; model_name?: string | null; status: string
}

type CodeLocation = {
  path: string; start_line: number; end_line: number
  line_number?: number; log_line_numbers?: number[]; changed_in_deployment?: boolean | null
}
type CodeRow = { commit_sha: string; snippet_id: number; path: string; line_number: number }
type Trace = { log_line_number: number; exception_type?: string | null }
export type SourceLink = {
  path: string; line: number; sha: string; deployed: string
  frame: number; changed?: boolean | null
  logs: { line: number; exception?: string | null }[]
}
type EvidenceLink = { text: string; line?: number | null; source?: SourceLink }

export type Data = {
  generation_attempts?: GenerationAttempt[]
  agent_metrics: { steps?: ModelStep[]; duration_ms: number; cost: { credits: string } | null } | null
  analyzed_lines: number; fallback_reason: string | null
  errors: { line_number: number; level: string; message: string }[]
  final_report: Report | null
  report: {
    summary: string; assessment: string; next_steps: string[]
    hypotheses: (Omit<Finding, 'evidence_ids'> & { line_numbers: number[] })[]
  } | null
  code_context?: {
    commit_sha: string; deployed_at?: string; status?: string; locations: CodeLocation[]
  } | null
  git_revision?: { commit_sha: string | null; deployed_at: string | null; status: string } | null
  verified_code_evidence?: CodeRow[] | null
  stack_traces?: Trace[]
  code_analysis?: { status: string } | null
  git: { commits: { commit_sha: string; summary: string }[] } | null
  api_errors: { request_id: string; method: string; route: string; status_code: number; line_number: number | null }[]
}
export type Detail = Run & { result: Data | null }
export type Snapshot = {
  source_path: string; window_start: string; window_end: string
  lines: { line_number: number; raw_line: string }[]
}
export type Page<T> = { items: T[]; more: boolean }
type Key = { id: string }
type Query = { offset?: number; limit?: number }
export type Operations = {
  incidents: [Query & { status?: Status }, Page<Incident>]
  incident: [Key, Incident]
  createIncident: [{ data: IncidentDraft }, Incident]
  changeStatus: [Key & { status: Status }, Incident]
  runs: [Query & { incidentId?: string }, Page<Run>]
  run: [Key, Detail]
  serviceOptions: [undefined, { id: string; name: string; environment: string }[]]
  profiles: [undefined, Profile[]]
  createRun: [{ data: RunDraft }, Run]
  startRun: [Key, Run]
  snapshot: [Key, Snapshot]
  exportReport: [Key & { format: 'markdown' | 'json' }, string]
}

export function phase(run: Pick<Run, 'status' | 'queued_at'>) {
  return run.status === 'pending' && run.queued_at ? 'queued' : run.status
}

export function active(run: Run) {
  return phase(run) === 'queued' || run.status === 'running'
}

export function reportFor(data: Data): Report | null {
  if (data.final_report) return data.final_report
  const legacy = data.report
  if (!legacy) return null
  return {
    assessment: legacy.assessment,
    next_steps: legacy.next_steps,
    sections: [{
      source: 'log', status: 'completed', summary: legacy.summary,
      findings: legacy.hypotheses.map(item => ({
        explanation: item.explanation, confidence: item.confidence,
        evidence_ids: item.line_numbers.map(number => 'log:' + number),
      })),
    }],
  }
}

function validLine(value: number | null): value is number {
  return value !== null && Number.isSafeInteger(value) && value > 0
}

function sourceReference(id: string, match: RegExpExecArray, data: Data): EvidenceLink {
  const context = data.code_context
  const snippet = Number(match[2])
  const line = Number(match[3])
  const location = context?.locations[snippet - 1]
  if (!context || context.commit_sha !== match[1] || !location?.path || !validLine(line)
    || !validLine(location.start_line) || !validLine(location.end_line)
    || line < location.start_line || line > location.end_line) return { text: id }

  const sha = context.commit_sha
  const text = location.path + ':' + line + ' · ' + sha.slice(0, 10)
  const rows = data.verified_code_evidence
  if (rows == null) return { text }

  const revision = data.git_revision
  const deployed = context.deployed_at
  const frame = location.line_number
  const numbers = location.log_line_numbers
  const hits = rows.filter(row => row.commit_sha === sha && row.snippet_id === snippet && row.line_number === line)
  if (hits.length !== 1 || hits[0]?.path !== location.path || context.status !== 'available'
    || revision?.status !== 'verified' || revision.commit_sha !== sha || !revision.deployed_at
    || !deployed || revision.deployed_at !== deployed || !Number.isFinite(Date.parse(deployed))
    || !frame || !Number.isSafeInteger(frame) || frame < location.start_line || frame > location.end_line
    || !numbers?.length || !numbers.every(validLine)) return { text: id }

  const traces = new Map(data.stack_traces?.map(trace => [trace.log_line_number, trace]))
  if (!numbers.every(number => traces.has(number))) return { text: id }
  const logs = [...new Set(numbers)].map(number => ({ line: number, exception: traces.get(number)?.exception_type }))
  return { text, source: { path: location.path, line, sha, deployed, frame, changed: location.changed_in_deployment, logs } }
}

export function reference(id: string, data: Data): EvidenceLink {
  const match = /^log:([1-9]\d*)$/.exec(id)
  if (match) {
    const line = Number(match[1])
    return validLine(line) ? { text: id, line } : { text: id }
  }
  const code = /^code:([a-f0-9]{40}|[a-f0-9]{64}):([1-9]\d*):([1-9]\d*)$/.exec(id)
  if (code) return sourceReference(id, code, data)
  const commit = data.git?.commits.find(row => 'git:' + row.commit_sha === id)
  if (commit) return { text: commit.commit_sha.slice(0, 10) + ' · ' + commit.summary }
  const request = data.api_errors.find(row => 'api:' + row.request_id === id)
  if (request) {
    const text = [request.method, request.route, request.status_code].join(' ')
    return validLine(request.line_number) ? { text, line: request.line_number } : { text }
  }
  return { text: id }
}
