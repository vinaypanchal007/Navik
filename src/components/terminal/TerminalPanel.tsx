import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { PackageCheck, Square, Trash2 } from 'lucide-react'
import { parseCommandLine } from '../../lib/commandLine.ts'
import {
  ApiRequestError,
  approveDependencyInstallation,
  createDependencyApproval,
  listTerminalProfiles,
  releaseTerminalDependencySandbox,
  runTerminalFile,
  startTerminalExecution,
  terminalExecution,
  terminalExecutions,
  getDependencyApproval,
  listDependencyApprovals,
  listDependencyManagers,
  rejectDependencyInstallation,
  type DependencyApproval,
  type DependencyManagerCatalog,
  type TerminalExecution,
  type TerminalProfile,
} from '../../lib/api.ts'
import { detectedProfile, runtimeEntry } from '../../lib/runtimeEntry.ts'

const installStages: Record<string, string> = {
  checking_cache: 'checking approved cache',
  fetching: 'fetching from approved registries',
  installing_offline: 'installing offline',
}

export interface TerminalControls {
  runFile: () => void
}

export function TerminalPanel({ project, controls, onExecution, activePath, savedPaths, unsavedPaths }: {
  project: string
  controls: Ref<TerminalControls>
  onExecution: (execution: TerminalExecution | undefined) => void
  activePath?: string
  savedPaths: string[]
  unsavedPaths: string[]
}) {
  const [override, setOverride] = useState('')
  const [profiles, setProfiles] = useState<TerminalProfile[]>([])
  const [profileError, setProfileError] = useState('')
  const detected = activePath ? detectedProfile(profiles, activePath, savedPaths) : undefined
  const profile = override ? profiles.find(item => item.id === override)
    : detected ?? profiles.find(item => item.available) ?? profiles[0]
  const [command, setCommand] = useState('')
  const [cleared, setCleared] = useState<{ id: string; length: number }>()
  const [liveOutput, setLiveOutput] = useState<{ id: string; text: string; length: number }>({ id: '', text: '', length: 0 })
  const review = useRef<HTMLDialogElement>(null)
  const viewport = useRef<HTMLDivElement>(null)
  const executionLock = useRef(false)
  const [execution, setExecution] = useState<TerminalExecution>()
  const [history, setHistory] = useState<TerminalExecution[]>([])
  const [loading, setLoading] = useState(true)
  const [executionError, setExecutionError] = useState('')
  const [busy, setBusy] = useState(false)
  const [sandboxes, setSandboxes] = useState<Record<string, string>>({})
  const [catalog, setCatalog] = useState<DependencyManagerCatalog | null>(null)
  const [managerId, setManagerId] = useState('')
  const [dependencyApproval, setDependencyApproval] = useState<DependencyApproval | null>(null)
  const [dependencyOutput, setDependencyOutput] = useState('')
  const [dependencyBusy, setDependencyBusy] = useState(false)
  const [dependencyError, setDependencyError] = useState('')

  useEffect(() => {
    let active = true
    listTerminalProfiles().then(result => {
      if (active) setProfiles(result.profiles)
    }).catch(error => {
      if (active) setProfileError(error instanceof Error ? error.message : 'Runtime profiles could not be loaded.')
    })
    return () => { active = false }
  }, [project])

  useEffect(() => {
    if (!project) return
    let active = true
    terminalExecutions(project).then(records => {
      if (!active) return
      setHistory(records)
      setExecution(current => current ?? records[0])
    }).catch(error => {
      if (active) setExecutionError(error.message)
    }).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [project])

  const applyingApproval = dependencyApproval?.status === 'applying' ? dependencyApproval.id : null
  useEffect(() => {
    if (!applyingApproval) return
    let active = true
    let timer: number
    async function poll(id: string) {
      try {
        const result = await getDependencyApproval(project, id)
        if (!active) return
        if (result.status === 'applying' || result.status === 'pending') {
          if (result.status === 'applying') setDependencyApproval(result)
          timer = window.setTimeout(() => void poll(id), 1500)
          return
        }
        if (result.execution_id) {
          const execution = await terminalExecution(project, result.execution_id)
          if (!active) return
          setDependencyOutput(`${execution.stdout}${execution.stderr}\nStatus: ${execution.status}`)
        }
        setDependencyApproval(result)
        if (result.status === 'approved' && result.sandbox_id) {
          setSandboxes(current => ({ ...current, [result.runtime_id]: result.sandbox_id! }))
        }
      } catch (error) {
        if (active) setDependencyError(error instanceof Error ? error.message : 'Installation status is unavailable.')
      }
    }
    void poll(applyingApproval)
    return () => { active = false; window.clearTimeout(timer) }
  }, [applyingApproval, project])

  const running = history.some(item => ['pending', 'starting', 'running'].includes(item.status))
    || Boolean(execution && ['pending', 'starting', 'running'].includes(execution.status))
  const executionId = execution?.id
  const activeId = history.find(item => ['pending', 'starting', 'running'].includes(item.status))?.id
  const streamId = activeId ?? (running ? executionId : undefined)
  useEffect(() => {
    if (!streamId) return
    const stream = new EventSource(`/api/projects/${encodeURIComponent(project)}/terminal/executions/${encodeURIComponent(streamId)}/stream`)
    let text = ''
    let length = 0
    const append = (event: MessageEvent<string>) => {
      const data = JSON.parse(event.data) as { text?: string }
      if (typeof data.text === 'string') {
        text = (text + data.text).slice(-262144)
        length += data.text.length
        setLiveOutput({ id: streamId, text, length })
      }
    }
    stream.addEventListener('execution_stdout', append)
    stream.addEventListener('execution_stderr', append)
    stream.onerror = () => stream.close()
    return () => stream.close()
  }, [project, streamId])
  useEffect(() => {
    onExecution(execution)
  }, [execution, onExecution])
  useEffect(() => {
    const element = viewport.current
    if (element) element.scrollTop = element.scrollHeight
  }, [execution, liveOutput])

  useEffect(() => {
    if (!streamId) return
    let active = true
    let timer: number
    async function poll(id: string) {
      try {
        const result = await terminalExecution(project, id)
        if (!active) return
        setExecution(current => current?.id === id ? result : current)
        setHistory(items => items.map(item => item.id === id ? result : item))
        setExecutionError('')
        if (['pending', 'starting', 'running'].includes(result.status)) {
          timer = window.setTimeout(() => void poll(id), 1000)
        }
      } catch (error) {
        if (active) {
          setExecutionError(error instanceof Error ? error.message : 'Execution status is unavailable.')
          if (error instanceof ApiRequestError && [401, 403, 404].includes(error.status)) {
            setExecution(current => current?.id === id ? undefined : current)
            setHistory(items => items.filter(item => item.id !== id))
          } else {
            timer = window.setTimeout(() => void poll(id), 3000)
          }
        }
      }
    }
    void poll(streamId)
    return () => { active = false; window.clearTimeout(timer) }
  }, [project, streamId])

  useEffect(() => {
    let active = true
    Promise.all([listDependencyManagers(project), listDependencyApprovals(project)])
      .then(async ([result, approvals]) => {
        if (!active) return
        setCatalog(result)
        const latestApproval = approvals.find(item => item.status === 'pending') ?? approvals[0] ?? null
        setDependencyApproval(latestApproval)
        setSandboxes(Object.fromEntries(approvals.filter(item => item.status === 'approved' && item.sandbox_id)
          .reverse().map(item => [item.runtime_id, item.sandbox_id!])))
        if (latestApproval?.execution_id) {
          const install = await terminalExecution(project, latestApproval.execution_id)
          if (active) setDependencyOutput(`${install.stdout}${install.stderr}\nStatus: ${install.status}; exit: ${install.exit_code ?? 'unknown'}`)
        }
      })
      .catch(error => {
        if (active) setDependencyError(error instanceof Error ? error.message : 'Dependency managers could not be loaded.')
      })
    return () => {
      active = false
    }
  }, [project])

  const catalogBusy = !catalog && !dependencyError
  const runtimeManagers = catalog?.managers.filter(item => item.runtime_id === profile?.runtime_id) ?? []
  const availableManagers = runtimeManagers.filter(item => item.available)
  const selectedManager = availableManagers.find(item => item.manager_id === managerId) ?? availableManagers[0]

  async function releaseSandbox(runtimeId: string, sandboxId: string) {
    setDependencyBusy(true)
    setDependencyError('')
    try {
      await releaseTerminalDependencySandbox(project, sandboxId)
      setSandboxes(current => ({ ...current, [runtimeId]: '' }))
      setDependencyApproval(current => current?.sandbox_id === sandboxId ? { ...current, sandbox_id: null } : current)
    } catch (error) {
      setDependencyError(error instanceof Error ? error.message : 'Could not release the dependency sandbox.')
    } finally {
      setDependencyBusy(false)
    }
  }

  async function run(start: () => Promise<TerminalExecution>) {
    if (!project || executionLock.current) return
    if (running || loading) {
      setExecutionError(running ? 'An execution is already active. Stop it or wait for it to finish.' : 'Execution history is still loading.')
      return
    }
    executionLock.current = true
    setBusy(true)
    setCleared(undefined)
    setExecutionError('')
    try {
      const result = await start()
      setExecution(result)
      setHistory(items => [result, ...items].slice(0, 10))
    } catch (error) {
      setExecutionError(error instanceof Error ? error.message : 'Execution failed.')
    } finally {
      executionLock.current = false
      setBusy(false)
    }
  }

  useImperativeHandle(controls, () => ({
    runFile() {
      if (!profile?.available) {
        setExecutionError(profile?.reason || profileError || 'Runtime profiles are still loading.')
        return
      }
      const entry = activePath && runtimeEntry(profile, activePath, savedPaths)
      if (!entry) {
        setExecutionError(`Choose a saved ${profile.label} entry file or select another runtime.`)
        return
      }
      if (!savedPaths.includes(entry) || unsavedPaths.includes(entry)) {
        setExecutionError('Save the project entry file before running it.')
        return
      }
      void run(() => runTerminalFile(project, profile.id, entry, sandboxes[profile.runtime_id] || undefined))
    },
  }))

  async function stop() {
    if (!streamId || executionLock.current) return
    executionLock.current = true
    setBusy(true)
    try {
      const result = await terminalExecution(project, streamId, true)
      setExecution(current => current?.id === result.id ? result : current)
      setHistory(items => items.map(item => item.id === result.id ? result : item))
    } catch (error) {
      setExecutionError(error instanceof Error ? error.message : 'Cancellation failed.')
    } finally {
      executionLock.current = false
      setBusy(false)
    }
  }

  const streaming = streamId === executionId && liveOutput.id === executionId
  const clearedSelection = Boolean(cleared && cleared.id === executionId)
  const clearOffset = clearedSelection ? Math.max(0, (cleared?.length ?? 0) - (liveOutput.length - liveOutput.text.length)) : 0
  const visibleOutput = streaming ? liveOutput.text.slice(clearOffset) : clearedSelection ? '' : execution?.stdout
  return <section className="flex h-full min-h-0 flex-col bg-canvas text-xs" aria-label="Terminal">
    <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line px-3 py-1.5">
      <select aria-label="Runtime" value={override} onChange={event => setOverride(event.target.value)}>
        <option value="">Auto{profile ? ` — ${profile.label}` : ''}</option>
        {profiles.map(item => <option key={item.id} value={item.id} disabled={!item.available}>
          {item.label}{item.reason ? ` — ${item.reason}` : ''}
        </option>)}
      </select>
      <button type="button" onClick={() => review.current?.showModal()}><PackageCheck size={14} /> Review Dependencies</button>
      <button type="button" disabled={!running || busy} onClick={() => void stop()}><Square size={13} /> Stop execution</button>
      <button type="button" onClick={() => { if (executionId) setCleared({ id: executionId, length: streaming ? liveOutput.length : 0 }) }}><Trash2 size={14} /> Clear terminal</button>
      {history.length > 0 && <select aria-label="Execution history" value={executionId ?? ''}
        onChange={event => { setCleared(undefined); setExecution(history.find(item => item.id === event.target.value)) }}>
        {history.map(item => <option key={item.id} value={item.id}>{item.runtime_id} / {item.status} / {item.id.slice(-6)}</option>)}
      </select>}
      <span role="status" className="ml-auto text-muted">{busy ? 'Working?' : running ? 'Executing' : execution?.status ?? (loading ? 'Loading?' : 'Ready')}</span>
    </div>
    <div ref={viewport} className="min-h-0 flex-1 overflow-auto px-3 py-2 font-mono" tabIndex={0} aria-label="Terminal output">
      {execution && (!clearedSelection || visibleOutput) && <>
        <p className="break-all text-muted">$ {execution.executable} {execution.arguments.map(arg => /\s/.test(arg) ? JSON.stringify(arg) : arg).join(' ')}</p>
        <pre className="whitespace-pre-wrap break-words">{visibleOutput}</pre>
        {!streaming && !clearedSelection && <pre className="whitespace-pre-wrap break-words text-red-500">{execution.stderr}</pre>}
        {execution.exit_code !== null && <p className="text-muted">Exit {execution.exit_code}</p>}
        {execution.output_truncated && <p className="text-muted">Output truncated by the sandbox limit.</p>}
        {execution.error_code && <p className="text-red-500">{execution.error_code === 'sandbox_limit'
          ? 'A running sandbox holds the runtime slot. Review Dependencies lists temporary sandboxes you can release.'
          : execution.error_code.replaceAll('_', ' ')}</p>}
      </>}
      {executionError && <p role="alert" className="text-red-500">{executionError}</p>}
    </div>
    <form className="flex shrink-0 flex-wrap items-center gap-2 border-t border-line p-2"
      onSubmit={event => {
        event.preventDefault()
        try {
          const [name, ...args] = parseCommandLine(command)
          if (!profile?.available || !profile.executables.includes(name)) {
            throw new Error(profile?.available ? `Use an approved ${profile.label} command, such as ${profile.example}.`
              : profile?.reason || 'Select an available runtime.')
          }
          void run(() => startTerminalExecution(project, profile.runtime_id, name, args, sandboxes[profile.runtime_id]))
        } catch (error) {
          setExecutionError(error instanceof Error ? error.message : 'Invalid command.')
        }
      }}>
      <span aria-hidden="true" className="font-mono text-accent">$</span>
      <input aria-label="Sandbox command" className="min-w-28 flex-1 font-mono" value={command}
        maxLength={8192} placeholder={profile?.available ? profile.example : 'Select an available runtime'}
        onChange={event => setCommand(event.target.value)} onKeyDown={event => {
          if (event.ctrlKey && event.key.toLowerCase() === 'c' && event.currentTarget.selectionStart === event.currentTarget.selectionEnd && running) {
            event.preventDefault()
            void stop()
          }
        }} />
      <button disabled={!profile?.available || loading || busy || running || !command.trim()} type="submit">Run</button>
      <p className="w-full text-muted">{profileError || profile?.reason || 'Structured offline sandbox execution. One execution at a time.'}</p>
    </form>
    <dialog ref={review} aria-labelledby="dependency-heading" className="m-auto max-h-[85dvh] w-[min(94vw,40rem)] overflow-auto rounded-md border border-line bg-panel p-4 text-ink backdrop:bg-black/55">
      <form method="dialog" className="mb-2 flex justify-end"><button>Close review</button></form>
    <section className="text-xs" aria-label="Dependency management">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="dependency-heading" className="mr-auto text-xs font-medium text-muted">
          Project dependencies ({catalog?.online_fetch_enabled ? 'restricted fetch' : 'offline only'})
        </h2>
        <select
          aria-label="Dependency manager"
          value={selectedManager?.manager_id ?? ''}
          onChange={event => setManagerId(event.target.value)}
          disabled={catalogBusy || availableManagers.length === 0 || dependencyBusy}
        >
          {availableManagers.map(manager => (
            <option key={manager.manager_id} value={manager.manager_id}>
              {manager.label} ({manager.runtime_id})
            </option>
          ))}
        </select>
        <button
          type="button"
          disabled={!project || !catalog?.enabled || !selectedManager || dependencyBusy
            || dependencyApproval?.status === 'pending' || Boolean(applyingApproval)}
          onClick={async () => {
            if (!project || !selectedManager || dependencyBusy) return
            setDependencyBusy(true)
            setDependencyError('')
            setDependencyOutput('')
            try {
              const approval = await createDependencyApproval(project, selectedManager.manager_id)
              setDependencyApproval(approval)
            } catch (error) {
              setDependencyError(error instanceof Error ? error.message : 'Dependency approval could not be created.')
            } finally {
              setDependencyBusy(false)
            }
          }}
        >
          {dependencyBusy && !dependencyApproval ? 'Preparing...' : 'Review install'}
        </button>
      </div>
      <p className="mt-2 text-[11px] text-faint">
        Save the dependency manifest, then choose Review install. {catalog?.online_fetch_enabled
          ? 'Supported Python, npm, and Maven manifests may use the restricted registry fetcher; execution sandboxes remain offline.'
          : 'Online fetching is disabled; only dependencies already available in the sandbox or project-local package files can be used.'}
        {' '}Installed files remain in temporary sandbox storage and are not written to the project workspace.
      </p>
      {!catalog?.enabled && !catalogBusy ? (
        <p className="mt-2 text-[11px] text-faint">Terminal execution is disabled by the backend.</p>
      ) : null}
      {profile && catalog && runtimeManagers.length === 0 && <p className="mt-2 text-faint">No dependency manager is registered for {profile.label}.</p>}
      {runtimeManagers.filter(manager => !manager.available).map(manager => (
        <p key={manager.manager_id} className="mt-1 text-[11px] text-faint">
          {manager.label} unavailable: {manager.reason}
        </p>
      ))}
      {Object.entries(sandboxes).filter(([, sandboxId]) => sandboxId).map(([runtimeId, sandboxId]) => (
        <button key={sandboxId} type="button" disabled={running || dependencyBusy || Boolean(applyingApproval)}
          className="workspace-button mt-2" onClick={() => void releaseSandbox(runtimeId, sandboxId)}>
          Release {profiles.find(item => item.runtime_id === runtimeId)?.label ?? runtimeId} dependency sandbox
        </button>
      ))}
      {dependencyError ? <p role="alert" className="mt-2 text-xs text-danger">{dependencyError}</p> : null}
      {dependencyApproval && dependencyApproval.status !== 'pending' ? (
        <div className="mt-2 text-[11px] text-faint">
          <p role="status">Latest {dependencyApproval.manager_label} operation: {
            dependencyApproval.status === 'applying'
              ? (installStages[dependencyApproval.progress ?? ''] ?? 'starting installation')
              : dependencyApproval.status
          }.</p>
          {dependencyApproval.cache_entry_id ? (
            <p>
              Verified bundle {dependencyApproval.cache_hit ? 'reused from cache' : 'saved to cache'}
              {dependencyApproval.cache_bytes !== null
                ? ` (${new Intl.NumberFormat().format(dependencyApproval.cache_bytes)} bytes)`
                : ''}.
            </p>
          ) : null}
        </div>
      ) : null}
      {dependencyApproval?.status === 'pending' ? (
        <div className="mt-3 rounded border border-accent/40 bg-raised p-2">
          <p className="text-xs text-muted">
            Approve {dependencyApproval.manager_label} for {dependencyApproval.runtime_id}?
          </p>
          <pre className="mt-1 whitespace-pre-wrap break-all text-[10px] text-faint">
            {JSON.stringify([dependencyApproval.executable, ...dependencyApproval.arguments])}
          </pre>
          <p className="mt-1 text-[10px] text-faint">
            Manifests: {dependencyApproval.manifest_paths.join(', ')}. Approval expires {new Date(dependencyApproval.expires_at).toLocaleTimeString()}.
          </p>
          {dependencyApproval.packages.length > 0 && <div className="mt-2 text-xs text-muted">
            <p>Requested packages ({dependencyApproval.package_count})</p>
            <ul className="max-h-24 overflow-auto font-mono">
              {dependencyApproval.packages.map((name, index) => <li key={`${name}-${index}`}>{name}</li>)}
            </ul>
          </div>}
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              disabled={dependencyBusy}
              onClick={async () => {
                if (!project || dependencyBusy) return
                setDependencyBusy(true)
                setDependencyError('')
                setDependencyApproval({ ...dependencyApproval, status: 'applying' })
                try {
                  const result = await approveDependencyInstallation(project, dependencyApproval.id)
                  setDependencyApproval(result.approval)
                  const text = `${result.execution.stdout}${result.execution.stderr}`
                  setDependencyOutput(`${text}\nStatus: ${result.execution.status}; exit: ${result.execution.exit_code ?? 'unknown'}`)
                  if (result.approval.status === 'approved') {
                    setSandboxes(current => ({ ...current, [result.approval.runtime_id]: result.approval.sandbox_id ?? '' }))
                  }
                } catch (error) {
                  setDependencyError(error instanceof Error ? error.message : 'Dependency installation failed.')
                  try {
                    setDependencyApproval(await getDependencyApproval(project, dependencyApproval.id))
                  } catch (refreshError) {
                    setDependencyError(
                      `${error instanceof Error ? error.message : 'Dependency installation failed.'} ${
                        refreshError instanceof Error ? `Approval status could not be refreshed: ${refreshError.message}` : ''
                      }`,
                    )
                  }
                } finally {
                  setDependencyBusy(false)
                }
              }}
            >
              {dependencyBusy ? 'Installing...' : 'Approve and install'}
            </button>
            <button
              type="button"
              disabled={dependencyBusy}
              onClick={async () => {
                if (!project || dependencyBusy) return
                setDependencyBusy(true)
                setDependencyError('')
                try {
                  const result = await rejectDependencyInstallation(project, dependencyApproval.id)
                  setDependencyApproval(result.approval)
                } catch (error) {
                  setDependencyError(error instanceof Error ? error.message : 'Dependency approval could not be rejected.')
                  try {
                    setDependencyApproval(await getDependencyApproval(project, dependencyApproval.id))
                  } catch (refreshError) {
                    setDependencyError(
                      `${error instanceof Error ? error.message : 'Dependency approval could not be rejected.'} ${
                        refreshError instanceof Error ? `Approval status could not be refreshed: ${refreshError.message}` : ''
                      }`,
                    )
                  }
                } finally {
                  setDependencyBusy(false)
                }
              }}
            >
              Reject
            </button>
          </div>
        </div>
      ) : null}
      {dependencyOutput ? (
        <pre className="mt-3 max-h-40 overflow-auto whitespace-pre-wrap text-[11px] text-ink">{dependencyOutput}</pre>
      ) : null}
    </section>
    </dialog>
  </section>
}
