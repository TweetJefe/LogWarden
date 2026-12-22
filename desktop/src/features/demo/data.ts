export const filters = ['all', 'open', 'acknowledged', 'resolved'] as const
export type Filter = (typeof filters)[number]

export type Sample = {
  id: string
  title: string
  service: string
  status: Exclude<Filter, 'all'>
  code: number
  events: number
  log: string
}

export const samples: Sample[] = [
  { id: 'INC-024', title: 'timeout', service: 'payments', status: 'open', code: 504, events: 128,
    log: 'ERROR POST /checkout · TimeoutError: gateway did not respond within 5000ms' },
  { id: 'INC-023', title: 'database', service: 'orders', status: 'open', code: 500, events: 52,
    log: 'ERROR POST /orders · PoolTimeout: no available connections after 30s' },
  { id: 'INC-022', title: 'expired', service: 'auth', status: 'acknowledged', code: 401, events: 37,
    log: 'WARN POST /auth/refresh · Session expired' },
  { id: 'INC-021', title: 'upstream', service: 'payments', status: 'acknowledged', code: 503, events: 21,
    log: 'ERROR GET /payments · No upstream instances available' },
  { id: 'INC-020', title: 'retries', service: 'orders', status: 'resolved', code: 502, events: 17,
    log: 'ERROR POST /dispatch · Delivery retry limit reached after 3 attempts' },
  { id: 'INC-019', title: 'missing', service: 'catalog', status: 'resolved', code: 404, events: 5,
    log: 'WARN GET /catalog/items/432 · Product not found' },
]

export const services = [...new Set(samples.map(item => item.service))]

export function matchSamples(status: Filter, query: string, title: (key: string) => string) {
  const needle = query.trim().toLowerCase()
  return samples.filter(item => {
    if (status !== 'all' && item.status !== status) return false
    return [item.id, item.service, title(item.title), String(item.code)]
      .some(value => value.toLowerCase().includes(needle))
  })
}
