import type { Page } from '../operations/data'
import type { Server } from '../../shared/client'

type Key = { id: string }
type PageRequest = { offset: number }
type Edit<T> = { id?: string; data: Partial<T> }
export type Service = Key & {
  name: string; environment: string; log_path: string; description: string
  is_monitoring_enabled: boolean; auto_investigation: boolean; auto_model_profile_id: string | null; auto_openrouter_model: string | null
}
type Monitor = { entries_read: number; invalid_lines: number; byte_offset: number; last_checked_at: string | null; last_error: string | null }
export type Rule = Key & {
  name: string; level: string | null; status_code: number | null
  threshold: number; window_seconds: number; dedup_window_seconds: number; is_enabled: boolean
}
type Group = { group_id: string; incident_id: string | null; rule_name: string; last_seen_at: string; occurrence_count: number }
export type Provider = Key & {
  name: string; provider_type: string; base_url: string | null; has_api_key: boolean
  is_enabled: boolean; is_default: boolean; output_mode: string | null
  max_http_attempts_per_run: number | null; max_output_tokens_per_run: number | null
  max_input_bytes_per_run: number | null; max_cost_per_run: string | null
}
export type Model = Key & {
  name: string; provider_id: string; provider_type: string; model_name: string; free_fallback_models?: string[]; temperature: number | null
  timeout_seconds: number | null
  is_enabled: boolean; provider_enabled: boolean; max_output_tokens: number | null
}
type Check = { status: string; latency_ms: number | null }
export type Catalog = Check & { models: { id: string; name: string; context_length: number | null }[] }
type Totals = {
  investigations: number; http_attempts: number; reported_credits: string | null; priced_attempts: number
  input_tokens: number | null; output_tokens: number | null; failed: number; blocked_steps: number
}
type Usage = { totals: Totals; by_model: (Totals & { model_provider: string; model_name: string })[] }
export type Member = Key & { updated_at: string; username: string; role: string; is_active: boolean; last_login_at: string | null }
export type Login = Key & { created_at: string; expires_at: string; is_current: boolean }
type Password = { current_password: string; new_password: string }
type Revocation = { all: true } | { session: Login }
type Audit = Key & { action: string; created_at: string; actor_id: string | null; target_user_id: string; details: Record<string, unknown> }
type Note = Key & {
  incident_id: string | null; investigation_id: string | null; created_at: string; read_at: string | null
  service_name: string | null; kind: string; budget: { period: string; limit: string; used: string } | null
}
export type Operation = 'status' | 'start' | 'stop' | 'install' | 'update' | 'list' | 'create' | 'download' | 'restore' | 'uninstall' | 'purge'
export type Job = {
  serverId: string; operation: Operation; status: 'running' | 'confirm' | 'admin' | 'succeeded' | 'cancelled' | 'failed'
  token?: string; phrase?: string; message?: string; version?: string; total?: number; done?: number
  containers?: { name: string; state: string; health: string; exit_code: number }[]
  canStart?: boolean; canStop?: boolean
  backups?: { id: string; kind: string; size: number; version: string; created_at: number }[]
}
export type Administration = {
  services: [PageRequest, Page<Service>]
  monitor: [Key, Monitor]
  saveService: [Edit<Service>, Service]
  deleteService: [Key, null]
  rules: [Key & PageRequest, Page<Rule>]
  groups: [Key & PageRequest, Page<Group>]
  saveRule: [Edit<Rule> & { serviceId: string }, Rule]
  deleteRule: [Key & { serviceId: string }, null]
  providers: [undefined, Provider[]]
  saveProvider: [Edit<Provider & { api_key: string | null }>, Provider]
  deleteProvider: [Key, null]
  checkProvider: [Key, Check]
  catalog: [Key, Catalog]
  modelProfiles: [undefined, Model[]]
  saveProfile: [Edit<Model>, Model]
  deleteProfile: [Key, null]
  usage: [{ period: string }, Usage]
  users: [PageRequest & { search?: string }, Page<Member>]
  createUser: [{ data: { username: string; password: string } }, Member]
  renameUser: [Key & { data: { username: string } }, Member]
  setRole: [Key & { data: { role: string } }, Member]
  setActive: [Key & { data: { is_active: boolean } }, Member]
  resetPassword: [Key & { data: Password }, null]
  password: [{ data: Password }, null]
  sessions: [PageRequest, Page<Login>]
  userSessions: [Key & PageRequest, Page<Login>]
  revoke: [Revocation, null]
  revokeUser: [Key & Revocation, null]
  audit: [PageRequest, Page<Audit>]
  notifications: [PageRequest & { unread: boolean }, Page<Note>]
  markRead: [{ data: { ids: string[] } }, null]
  maintenance: [undefined, Job | null]
  begin: [{ server: Server; operation: Operation; passphrase: string; sudo: boolean; backupId?: string }, Job]
  reply: [{ token: string; approve: boolean; phrase?: string; credentials?: { username: string; password: string } }, Job]
}
