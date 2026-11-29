import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { createPortal } from 'react-dom'
import { Play, Square, StepForward, ArrowDownToLine, ArrowUpFromLine } from 'lucide-react'
import {
  currentDebug, decideDebug, proposeDebug, readDebug, sendDebug, stopDebug,
  type DebugApproval, type DebugSession,
} from '../../lib/api.ts'

const activeStatus = (status: string) => status === 'starting' || status === 'running'

export interface DebugControls {
  start: (path: string) => void
}

const actions = [
  { command: 'continue', label: 'Continue', Icon: Play },
  { command: 'next', label: 'Step Over', Icon: StepForward },
  { command: 'step', label: 'Step Into', Icon: ArrowDownToLine },
  { command: 'return', label: 'Step Out', Icon: ArrowUpFromLine },
]

export function DebugPanel({ projectId, sidebar, controls, openConsole, isDirty }: {
  projectId: string
  sidebar: HTMLElement | null
  controls: Ref<DebugControls>
  openConsole: () => void
  isDirty: (path: string) => boolean
}) {
  const lock = useRef(false)
  const viewport = useRef<HTMLPreElement>(null)
  const [submittedOffset, setSubmittedOffset] = useState(-1)
  const [script, setScript] = useState('')
  const [approval, setApproval] = useState<DebugApproval>()
  const [sessionId, setSessionId] = useState<string>()
  const [session, setSession] = useState<DebugSession>()
  const [output, setOutput] = useState('')
  const [command, setCommand] = useState('')
  const [busy, setBusy] = useState(false)
  const [checking, setChecking] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [pollVersion, setPollVersion] = useState(0)

  useEffect(() => {
    let active = true
    currentDebug(projectId).then(result => {
      if (active && result.id) setSessionId(result.id)
    }).catch(failure => {
      if (active) setError(failure.message)
    }).finally(() => {
      if (active) setChecking(false)
    })
    return () => { active = false }
  }, [projectId])

  useEffect(() => {
    if (!sessionId) return
    let active = true
    let offset = 0
    let output = ''
    let timer: number
    const decoder = new TextDecoder()
    async function poll(id: string) {
      try {
        const result = await readDebug(projectId, id, offset)
        if (!active) return
        const bytes = Uint8Array.from(atob(result.output_base64), char => char.charCodeAt(0))
        offset = result.next_offset
        const more = activeStatus(result.status) || bytes.length === 32768
        output = (output + decoder.decode(bytes, { stream: more })).slice(-65536)
        setSession(result)
        setOutput(output)
        if (more) timer = window.setTimeout(() => void poll(id), 100)
      } catch (failure) {
        if (active) setError(failure instanceof Error ? failure.message : 'Debugger output is unavailable.')
      }
    }
    void poll(sessionId)
    return () => { active = false; window.clearTimeout(timer) }
  }, [projectId, sessionId, pollVersion])

  async function perform(action: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Debugger request failed.')
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  function input(text: string) {
    if (!sessionId || !text.trim() || session?.status !== 'running') return
    void perform(async () => {
      await sendDebug(projectId, sessionId, text + '\n')
      setSubmittedOffset(session.next_offset)
      setCommand('')
    })
  }

  const running = Boolean(sessionId && (!session || activeStatus(session.status)))
  const paused = session?.status === 'running' && session.next_offset > submittedOffset && /(?:^|[\r\n])\(Pdb\) $/.test(output)
  const labels: Record<string, string> = { starting: 'Starting', running: 'Running', exited: 'Completed', stopped: 'Stopped', timed_out: 'Timed out', failed: 'Error' }
  const status = approval ? 'Awaiting approval' : paused ? 'Paused at pdb prompt'
    : error ? 'Error' : session ? labels[session.status] ?? session.status : running ? 'Starting' : checking ? 'Checking session?' : 'Ready'

  function start(path: string) {
    if (running || checking || approval || lock.current) return
    const trimmed = path.trim()
    setScript(trimmed)
    void perform(async () => {
      if (!trimmed.endsWith('.py')) throw new Error('Choose a saved workspace Python file (.py).')
      if (isDirty(trimmed)) throw new Error('Save the script before requesting debug approval.')
      setApproval(await proposeDebug(projectId, trimmed))
      setNotice('')
    })
  }

  useImperativeHandle(controls, () => ({ start }))
  useEffect(() => {
    const element = viewport.current
    if (element) element.scrollTop = element.scrollHeight
  }, [output])

  const launch = <form className="flex flex-wrap items-center gap-2" onSubmit={event => {
    event.preventDefault()
    start(script)
  }}>
    <input aria-label="Python script path" className="w-full min-w-0 font-mono" placeholder="main.py" value={script}
      onChange={event => setScript(event.target.value)} required disabled={busy || running || Boolean(approval)} />
    <button type="submit" disabled={checking || busy || running || Boolean(approval)}><Play size={14} /> Start Debugging</button>
  </form>

  const review = approval && <section className="space-y-2 border-l-2 border-accent pl-2" aria-label="Debugger approval">
    <p>Approve Python pdb in the offline sandbox?</p>
    <p className="break-all font-mono">{approval.script}</p>
    <p className="text-muted">{approval.timeout}s limit ? Expires {new Date(approval.expires_at).toLocaleTimeString()}</p>
    <div className="flex flex-wrap gap-2">
      {(['approve', 'reject'] as const).map(decision => <button key={decision} type="button" disabled={busy}
        onClick={() => void perform(async () => {
          try {
            const result = await decideDebug(projectId, approval.id, decision)
            if (decision === 'approve') {
              setSession(result)
              setOutput('')
              setSubmittedOffset(-1)
              setSessionId(result.id)
              openConsole()
            } else {
              setNotice('Debugging rejected.')
            }
            setApproval(undefined)
          } catch (failure) {
            if (Date.parse(approval.expires_at) <= Date.now()) setApproval(undefined)
            throw failure
          }
        })}>{decision === 'approve' ? 'Approve debugging' : 'Reject'}</button>)}
    </div>
  </section>

  const alerts = <>
    {notice && <p role="status">{notice}</p>}
    {(error || session?.error) && <p role="alert" className="text-red-500">{error || session?.error}</p>}
  </>

  return <>
    {sidebar && createPortal(<div className="space-y-3 p-3 text-xs">
      <p className="font-medium text-ink">Run and Debug</p>
      <p role="status" className="text-muted">{status}</p>
      {launch}
      {review}
      {alerts}
      {['Breakpoints', 'Variables', 'Watch', 'Call Stack'].map(label => <section key={label} className="border-t border-line pt-2">
        <h3 className="font-medium">{label}</h3>
        <p className="text-muted">Requires a structured debug adapter.</p>
      </section>)}
    </div>, sidebar)}
    <section aria-label="Python debug console" className="flex h-full min-h-0 flex-col text-xs">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-1.5">
        {actions.map(({ command, label, Icon }) => <button key={command} type="button" title={label}
          disabled={busy || !paused} onClick={() => input(command)}><Icon size={14} /> {label}</button>)}
        <button type="button" title="Stop debugging" disabled={busy || !running} onClick={() => {
          if (!sessionId) return
          void perform(async () => {
            setSession(await stopDebug(projectId, sessionId))
            setPollVersion(value => value + 1)
          })
        }}><Square size={13} /> Stop</button>
        {error && sessionId && <button type="button" onClick={() => { setError(''); setPollVersion(value => value + 1) }}>Refresh output</button>}
        <span className="ml-auto text-muted" role="status">{status}{session?.exit_code != null && ` ? Exit ${session.exit_code}`}</span>
      </div>
      {!running && <div className="space-y-2 border-b border-line p-2">{approval ? review : launch}</div>}
      <pre ref={viewport} tabIndex={0} aria-label="Debugger output" className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap break-words p-3 font-mono">{output}</pre>
      <div className="px-3">{alerts}</div>
      {session?.status === 'running' && <form className="flex gap-2 border-t border-line p-2" onSubmit={event => {
        event.preventDefault()
        input(command)
      }}>
        <input aria-label="Debugger command" className="min-w-0 flex-1 font-mono" placeholder="pdb command" value={command} maxLength={512}
          onChange={event => setCommand(event.target.value)} disabled={busy} />
        <button type="submit" disabled={busy || !command.trim()}>Send</button>
      </form>}
    </section>
  </>
}
