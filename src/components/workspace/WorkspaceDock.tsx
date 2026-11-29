import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ChevronDown, Maximize2, Minimize2, PanelBottom, X } from 'lucide-react'
import { IconButton } from '../ui/IconButton.tsx'

const dockTabs = ['Problems', 'Output', 'Terminal', 'Debug Console', 'Ports'] as const
export type DockTab = typeof dockTabs[number]
export type DockMode = 'normal' | 'maximized' | 'collapsed' | 'closed'

export function WorkspaceDock({ tab, mode, setMode, open, children }: {
  tab: DockTab
  mode: DockMode
  setMode: (mode: DockMode) => void
  open: (tab: DockTab) => void
  children: Record<DockTab, ReactNode>
}) {
  const [height, setHeight] = useState(260)
  const [maximum, setMaximum] = useState(320)
  const dock = useRef<HTMLElement>(null)
  const handle = useRef<{ y: number; height: number } | undefined>(undefined)
  const tabIndex = dockTabs.indexOf(tab)
  useEffect(() => {
    const container = dock.current?.parentElement
    if (!container) return
    const observer = new ResizeObserver(() => {
      setMaximum(Math.max(100, Math.floor(container.clientHeight * 0.65)))
    })
    observer.observe(container)
    return () => observer.disconnect()
  }, [])
  function resize(value: number) {
    setHeight(Math.max(100, Math.min(value, maximum)))
  }

  return <section ref={dock} aria-label="Workspace bottom panel" hidden={mode === 'closed'}
    className={mode === 'maximized' ? 'relative min-h-0 flex-1 overflow-hidden border-t border-line bg-panel' : 'relative shrink-0 overflow-hidden border-t border-line bg-panel'}
    style={mode === 'normal' ? { height, maxHeight: '65%' } : mode === 'collapsed' ? { height: 36 } : undefined}>
    {mode === 'normal' && <div role="separator" aria-label="Bottom panel height" aria-orientation="horizontal" aria-valuemin={100}
      aria-valuenow={Math.min(height, maximum)} aria-valuemax={maximum}
      tabIndex={0} className="absolute inset-x-0 top-0 z-10 h-1 cursor-ns-resize touch-none hover:bg-accent focus-visible:bg-accent"
      onPointerDown={event => {
        event.currentTarget.setPointerCapture(event.pointerId)
        handle.current = { y: event.clientY, height: dock.current?.clientHeight ?? height }
      }}
      onPointerMove={event => {
        if (handle.current) resize(handle.current.height + handle.current.y - event.clientY)
      }}
      onLostPointerCapture={() => { handle.current = undefined }}
      onKeyDown={event => {
        if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
        event.preventDefault()
        resize((dock.current?.clientHeight ?? height) + (event.key === 'ArrowUp' ? 16 : -16))
      }} />}
    <div className="flex h-9 items-center border-b border-line">
      <div role="tablist" aria-label="Workspace panels" className="flex min-w-0 flex-1 items-center overflow-x-auto px-1"
        onKeyDown={event => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
          event.preventDefault()
          const index = event.key === 'Home' ? 0 : event.key === 'End' ? dockTabs.length - 1
            : (tabIndex + (event.key === 'ArrowRight' ? 1 : -1) + dockTabs.length) % dockTabs.length
          open(dockTabs[index])
          event.currentTarget.querySelectorAll('button')[index]?.focus()
        }}>
        {dockTabs.map((name, index) => <button key={name} id={`navik-dock-tab-${index}`} type="button" role="tab"
          aria-selected={tab === name} aria-controls={`navik-dock-panel-${index}`} tabIndex={tab === name ? 0 : -1}
          className={`dock-tab shrink-0 uppercase ${tab === name ? 'dock-tab-active' : ''}`}
          onClick={() => open(name)}>{name}</button>)}
      </div>
      <IconButton className="size-7" label={mode === 'collapsed' ? 'Expand panel' : 'Collapse panel'}
        onClick={() => setMode(mode === 'collapsed' ? 'normal' : 'collapsed')}>
        {mode === 'collapsed' ? <PanelBottom size={14} /> : <ChevronDown size={15} />}
      </IconButton>
      <IconButton className="size-7" label={mode === 'maximized' ? 'Restore panel' : 'Maximize panel'}
        onClick={() => setMode(mode === 'maximized' ? 'normal' : 'maximized')}>
        {mode === 'maximized' ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
      </IconButton>
      <IconButton className="size-7" label="Close panel" onClick={() => setMode('closed')}><X size={16} /></IconButton>
    </div>
    {dockTabs.map((name, index) => <div key={name} id={`navik-dock-panel-${index}`} role="tabpanel"
      aria-labelledby={`navik-dock-tab-${index}`} hidden={tab !== name || mode === 'collapsed' || mode === 'closed'}
      className="absolute inset-x-0 bottom-0 top-9 overflow-auto">{children[name]}</div>)}
  </section>
}
