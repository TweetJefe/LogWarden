import { describe, expect, it } from 'vitest'
import { active, phase, reference, reportFor, transitions, type Detail, type Run } from './data'
import { enOperations, ruOperations } from './translations'

const result: NonNullable<Detail['result']> = {
  analyzed_lines: 1, agent_metrics: null, errors: [], report: null, final_report: null, fallback_reason: null,
  api_errors: [{ method: 'GET', route: '/orders', request_id: 'r1', line_number: 71, status_code: 500 }],
  git: { commits: [{ commit_sha: 'abc123', summary: 'Adjust pool' }] },
}

describe('investigation workspace', () => {
  it('distinguishes a draft from a queued run and stops polling after completion', () => {
    const run: Run = {
      id: 'a', incident_id: 'b', status: 'pending', model_provider: 'local', model_name: 'log-errors',
      queued_at: null, created_at: '2026-01-01', finished_at: null, error_message: null, local_only: true,
    }
    expect(active(run)).toBe(false)
    run.queued_at = run.created_at
    expect(phase(run)).toBe('queued')
    expect(active(run)).toBe(true)
    expect(active({ ...run, status: 'running' })).toBe(true)
    for (const status of ['completed', 'failed', 'cancelled'] as const) {
      expect(active({ ...run, status })).toBe(false)
    }
  })

  it('exposes only valid incident transitions', () => {
    expect(transitions.open).toEqual(['acknowledged', 'resolved'])
    expect(transitions.acknowledged).toEqual(['resolved'])
    expect(transitions.resolved).toEqual(['open'])
  })

  it('resolves original snapshot lines and known sources without guessing references', () => {
    expect(reference('log:72', result).line).toBe(72)
    expect(reference('log:72abc', result).line).toBeUndefined()
    expect(reference('api:r1', result)).toEqual({ text: 'GET /orders 500', line: 71 })
    expect(reference('api:r2', result)).toEqual({ text: 'api:r2' })
    expect(reference('git:abc123', result).text).toContain('Adjust pool')
  })

  it('keeps citations in older reports and prefers the final report', () => {
    const legacy = {
      summary: 'Timeout', assessment: 'hypotheses', next_steps: ['Check pool'],
      hypotheses: [{ explanation: 'Saturation', confidence: 'low' as const, line_numbers: [3, 5] }],
    }
    expect(reportFor(result)).toBeNull()
    const report = reportFor({ ...result, report: legacy })
    expect(report?.sections[0]?.findings[0]?.evidence_ids).toEqual(['log:3', 'log:5'])
    expect(reportFor({ ...result, report: legacy, final_report: report })).toBe(report)
  })

  it('provides both languages for every workspace label', () => {
    for (const key of Object.keys(enOperations)) expect(ruOperations).toHaveProperty(key)
  })
})
