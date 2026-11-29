import { useEffect, useState } from 'react'
import { CircleCheck, CircleX, LoaderCircle } from 'lucide-react'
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
      Icon: LoaderCircle,
      className: 'text-faint',
    },
    connected: {
      label: 'Connected',
      Icon: CircleCheck,
      className: 'text-emerald-400',
    },
    disconnected: {
      label: 'Disconnected',
      Icon: CircleX,
      className: 'text-rose-400',
    },
  }
  const backend = presentation[connection.backend]
  const database = presentation[connection.database]
  const BackendIcon = backend.Icon
  const DatabaseIcon = database.Icon

  return (
    <div
      className="hidden shrink-0 items-center gap-3 text-[11px] sm:inline-flex"
      role="status"
      aria-live="polite"
      title={`Backend ${backend.label}; database ${database.label}`}
    >
      <span className={`inline-flex items-center gap-1.5 ${backend.className}`}>
        <BackendIcon className={`size-3.5 ${connection.backend === 'checking' ? 'animate-spin' : ''}`} aria-hidden="true" />
        Backend {backend.label}
      </span>
      <span className={`inline-flex items-center gap-1.5 ${database.className}`}>
        <DatabaseIcon className={`size-3.5 ${connection.database === 'checking' ? 'animate-spin' : ''}`} aria-hidden="true" />
        Database {database.label}
      </span>
    </div>
  )
}
