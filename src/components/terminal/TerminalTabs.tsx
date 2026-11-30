import { useCallback, useEffect, useRef, useState, type ComponentProps } from 'react'
import { Plus, Terminal, X } from 'lucide-react'
import type { TerminalExecution } from '../../lib/api.ts'
import { IconButton } from '../ui/IconButton.tsx'
import { TerminalPanel } from './TerminalPanel.tsx'

type TerminalTabsProps = Pick<ComponentProps<typeof TerminalPanel>,
  'project' | 'controls' | 'activePath' | 'savedPaths' | 'unsavedPaths' | 'onRuntimeProblem'> & {
    onExecution: (execution: TerminalExecution | undefined) => void
  }

export function TerminalTabs({ onExecution, controls, ...panelProps }: TerminalTabsProps) {
  const [sessions, setSessions] = useState([1])
  const [selected, setSelected] = useState<number | undefined>(1)
  const nextId = useRef(2)
  const [reports, setReports] = useState<Record<number, { execution?: TerminalExecution; locked: boolean }>>({})

  const report = useCallback((id: number, execution: TerminalExecution | undefined, locked: boolean) => {
    setReports(current => ({ ...current, [id]: { execution, locked } }))
  }, [])
  const selectedExecution = selected === undefined ? undefined : reports[selected]?.execution
  useEffect(() => {
    onExecution(selectedExecution)
  }, [selectedExecution, onExecution])

  function createTerminal() {
    const id = nextId.current++
    setSessions(current => [...current, id])
    setSelected(id)
  }

  function closeTerminal(id: number) {
    if (reports[id]?.locked) return
    const remaining = sessions.filter(session => session !== id)
    setSessions(remaining)
    setReports(current => {
      const next = { ...current }
      delete next[id]
      return next
    })
    if (selected === id) setSelected(remaining[Math.min(sessions.indexOf(id), remaining.length - 1)])
  }

  return (
    <div className="flex h-full min-h-0">
      <div className="min-w-0 flex-1">
        {sessions.map(id => (
          <div key={id} hidden={id !== selected} className="h-full">
            <TerminalPanel {...panelProps} sessionId={id} restoreLatest={id === 1} selected={id === selected}
              controls={id === selected ? controls : undefined} onSessionChange={report}
              otherTerminalBusy={sessions.some(other => other !== id && reports[other]?.locked)} />
          </div>
        ))}
        {selected === undefined && <p className="p-3 text-xs text-muted">Use + to open a terminal.</p>}
      </div>
      <aside aria-label="Terminal sessions" className="flex w-28 shrink-0 flex-col border-l border-line bg-sidebar sm:w-36">
        <div className="flex items-center justify-between gap-1 border-b border-line px-2 py-1">
          <span className="text-xs text-muted">Terminals</span>
          <IconButton label="New terminal" className="size-6" onClick={createTerminal}><Plus size={15} /></IconButton>
        </div>
        <ul className="min-h-0 flex-1 overflow-y-auto p-1">
          {sessions.map(id => (
            <li key={id} className="group flex items-center gap-0.5">
              <button type="button" aria-current={id === selected ? 'true' : undefined}
                className="flex min-w-0 flex-1 items-center gap-1.5 rounded px-1.5 py-1 text-left text-xs text-muted hover:bg-hover aria-current:bg-raised aria-current:text-ink"
                onClick={() => setSelected(id)}>
                <Terminal size={13} className="shrink-0" />
                <span className="truncate leading-4" title={`Terminal ${id}`}>Terminal {id}</span>
                {reports[id]?.locked && <span role="img" aria-label="Busy" className="ml-auto size-1.5 shrink-0 rounded-full bg-accent" />}
              </button>
              <IconButton label={`Close terminal ${id}`} className="size-5 pointer-fine:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
                title={reports[id]?.locked ? 'Stop or wait for the terminal before closing it' : `Close terminal ${id}`}
                disabled={reports[id]?.locked} onClick={() => closeTerminal(id)}><X size={12} /></IconButton>
            </li>
          ))}
        </ul>
      </aside>
    </div>
  )
}
