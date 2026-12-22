import type { Administration } from '../features/admin/types'
import type { Operations } from '../features/operations/data'
import { invoke, isTauri } from '@tauri-apps/api/core'

export type Draft = { name: string } & (
  | { kind: 'direct'; address: string }
  | {
      kind: 'ssh'
      server: { host: string; username: string; port: number }
      api_port: number
      install_dir: string
      private_key: string
    }
)
export type Server = Draft & { id: string }
export type Session = {
  user: { id: string; username: string; role: 'admin' | 'engineer' | 'viewer'; last_login_at: string | null }
  server: Server
}
type Login = { server: Server; passphrase?: string; credentials: { username: string; password: string } }
type Actions = Operations & Administration & {
  servers: [undefined, Server[]]
  save: [{ server: Draft; previous?: Server }, Server]
  remove: [{ server: Server }, null]
  check: [{ server: Server; passphrase?: string }, null]
  login: [Login, Session]
  refresh: [undefined, Session]
  session: [undefined, Session | null]
  logout: [undefined, null]
}
type Reply = { result: unknown } | { error: string }

export class ClientError extends Error {}

let socket: WebSocket | undefined
let queue = Promise.resolve()

function releaseSocket(ws: WebSocket) {
  return () => {
    if (socket === ws) socket = undefined
  }
}

function developmentRequest(request: object): Promise<Reply> {
  if (!import.meta.env.DEV) throw new ClientError('bridge')
  const ws = socket ??= new WebSocket('ws://127.0.0.1:1420/__logwarden')
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      ws.close()
      failed()
    }, 75000)
    function reset() {
      ws.onclose = releaseSocket(ws)
      clearTimeout(timer)
      ws.onopen = null
      ws.onmessage = null
      ws.onerror = null
    }
    function failed() {
      reset()
      if (socket === ws) socket = undefined
      reject(new ClientError('bridge'))
    }
    ws.onerror = ws.onclose = failed
    ws.onmessage = event => {
      reset()
      try {
        resolve(JSON.parse(event.data))
      } catch {
        ws.close()
        failed()
      }
    }
    const send = () => ws.send(JSON.stringify(request))
    if (ws.readyState === WebSocket.OPEN) send()
    else if (ws.readyState === WebSocket.CONNECTING) ws.onopen = send
    else failed()
  })
}

export function call<K extends keyof Actions>(
  action: K, ...args: Actions[K][0] extends undefined ? [] : [Actions[K][0]]
): Promise<Actions[K][1]> {
  const request = { ...args[0], action }
  const task = queue.then(async () => {
    const reply = isTauri()
      ? await invoke<Reply>('desktop_request', { request })
      : await developmentRequest(request)
    if ('error' in reply) throw new ClientError(reply.error)
    return reply.result as Actions[K][1]
  })
  queue = task.then(() => undefined, () => undefined)
  return task
}

export function address(server: Draft) {
  if (server.kind === 'direct') return server.address
  const { host, username, port } = server.server
  return `${username}@${host.includes(':') ? '[' + host + ']' : host}:${port}`
}
