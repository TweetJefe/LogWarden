import { spawn } from 'node:child_process'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import { WebSocketServer } from 'ws'
import type { Plugin } from 'vite'

export function desktopBridge(): Plugin {
  return {
    name: 'logwarden-local-desktop',
    apply: 'serve',
    configureServer(server) {
      if (!server.httpServer || process.env.TAURI_ENV_PLATFORM) return
      const root = dirname(server.config.root)
      const python = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
      const sockets = new WebSocketServer({ noServer: true, maxPayload: 65536 })
      server.httpServer.on('upgrade', (request, socket, head) => {
        if (request.url !== '/__logwarden') return
        const local = '127.0.0.1:1420'
        if (request.socket.remoteAddress !== '127.0.0.1' || request.headers.host !== local ||
            request.headers.origin !== 'http://' + local) {
          socket.destroy()
          return
        }
        sockets.handleUpgrade(request, socket, head, client => {
          const child = spawn(python, ['-X', 'utf8', '-u', '-m', 'logwarden.desktop.bridge'], {
            cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
          })
          const close = () => client.close()
          child.once('error', close)
          child.once('exit', close)
          child.stdin.on('error', close)
          createInterface({ input: child.stdout }).on('line', line => client.send(line))
          client.on('error', close)
          client.on('message', (message, binary) => {
            const line = message.toString()
            if (binary || /[\r\n]/.test(line) || !child.stdin.write(line + '\n')) client.close()
          })
          client.once('close', () => child.stdin.end())
        })
      })
      server.httpServer.once('close', () => {
        for (const client of sockets.clients) client.terminate()
        sockets.close()
      })
    },
  }
}
