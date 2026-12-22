import { invoke } from '@tauri-apps/api/core'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { address, call, ClientError, type Server } from './client'

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn(), isTauri: () => true }))

const ipc = vi.mocked(invoke)
const server: Server = { kind: 'direct', name: 'Local', address: 'http://localhost:8000', id: 'local' }

describe('desktop client', () => {
  beforeEach(() => ipc.mockReset())

  it('sends the selected profile to the native bridge', async () => {
    ipc.mockResolvedValueOnce({ result: null })
    await call('check', { server })
    expect(ipc).toHaveBeenCalledWith('desktop_request', { request: { action: 'check', server } })
  })

  it('keeps the session queue usable after an error', async () => {
    ipc.mockResolvedValueOnce({ error: 'expired' }).mockResolvedValueOnce({ result: [server] })
    const refresh = call('refresh')
    const list = call('servers')
    await expect(refresh).rejects.toEqual(new ClientError('expired'))
    await expect(list).resolves.toEqual([server])
  })

  it('does not send a second command until the first one finishes', async () => {
    let finish!: (value: unknown) => void
    ipc.mockReturnValueOnce(new Promise(resolve => { finish = resolve })).mockResolvedValueOnce({ result: [] })
    const logout = call('logout')
    const list = call('servers')
    await Promise.resolve()
    expect(ipc).toHaveBeenCalledTimes(1)
    finish({ result: null })
    await Promise.all([logout, list])
    expect(ipc).toHaveBeenCalledTimes(2)
  })

  it('formats an IPv6 SSH target without exposing the key path', () => {
    expect(address({
      kind: 'ssh', name: 'Lab', server: { host: '::1', username: 'dev', port: 2222 },
      api_port: 8000, private_key: '/keys/dev', install_dir: '/opt/logwarden',
    })).toBe('dev@[::1]:2222')
  })
})
