import { useEffect, useState } from 'react'
import { Database, Server } from 'lucide-react'
import { fetchDatabaseHealth, fetchHealth } from '../../lib/api.ts'

type ConnectionState = 'checking' | 'connected' | 'disconnected'

interface ConnectionStatus {
  backend: ConnectionState
  database: ConnectionState
}

export function BackendStatus() {
  const [connection, setConnection] = useState<ConnectionStatus>({
    backend: 'checking',
    database: 'checking',
  })

  useEffect(() => {
    let active = true

    const checkConnection = async () => {
      const [backend, database] = await Promise.allSettled([
        fetchHealth(),
        fetchDatabaseHealth(),
      ])
      const backendConnected =
        backend.status === 'fulfilled' &&
        backend.value.status === 'running' &&
        backend.value.backend_status === 'healthy'
      const databaseConnected =
        backendConnected &&
        database.status === 'fulfilled' &&
        database.value.database_status === 'connected'
      if (active) {
        setConnection({
          backend: backendConnected ? 'connected' : 'disconnected',
          database: databaseConnected ? 'connected' : 'disconnected',
        })
      }
    }

    void checkConnection()
    const intervalId = window.setInterval(() => void checkConnection(), 15_000)

    return () => {
      active = false
      window.clearInterval(intervalId)
    }
  }, [])

  const presentation = {
    checking: {
      label: 'Checking',
      className: 'text-faint',
    },
    connected: {
      label: 'Connected',
      className: 'text-emerald-400',
    },
    disconnected: {
      label: 'Disconnected',
      className: 'text-rose-400',
    },
  }
  const backend = presentation[connection.backend]
  const database = presentation[connection.database]

  return (
    <div
      className="inline-flex shrink-0 items-center gap-2"
      role="status"
      aria-live="polite"
    >
      <span className={backend.className} title={`Backend ${backend.label.toLowerCase()}`}>
        <Server className="size-4" aria-hidden="true" />
        <span className="sr-only">Backend {backend.label}</span>
      </span>
      <span className={database.className} title={`Database ${database.label.toLowerCase()}`}>
        <Database className="size-4" aria-hidden="true" />
        <span className="sr-only">Database {database.label}</span>
      </span>
    </div>
  )
}
