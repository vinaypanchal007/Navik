import { NavikLogo } from '../ui/NavikLogo.tsx'
import { Menu, PanelRight } from 'lucide-react'
import { useActiveConversation } from '../../hooks/useActiveConversation.ts'
import { cn } from '../../lib/cn.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import { IconButton } from '../ui/IconButton.tsx'
import { BackendStatus } from './BackendStatus.tsx'
import type { AppView } from '../../types/index.ts'

interface TopBarProps {
  compact: boolean
}

export function TopBar({ compact }: TopBarProps) {
  const view = useAppStore((state) => state.view)
  const setView = useAppStore((state) => state.setView)
  const activityOpen = useAppStore((state) => state.activityOpen)
  const toggleActivity = useAppStore((state) => state.toggleActivity)
  const setMobileNavOpen = useAppStore((state) => state.setMobileNavOpen)
  const projects = useAppStore((state) => state.projects)
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const chat = useActiveConversation()

  const project = projects.find((item) => item.id === activeProjectId)
  const title = view === 'chat' ? (chat?.title ?? 'Chat') : (project?.name ?? 'Workspace')

  return (
    <header className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-canvas px-3">
      {compact ? (
        <IconButton id="open-primary-sidebar" label="Open sidebar" onClick={() => setMobileNavOpen(true)}>
          <Menu className="size-4" />
        </IconButton>
      ) : null}

      <NavikLogo size={24} />

      <div className="flex rounded-md border border-line bg-sidebar p-0.5" role="tablist" aria-label="View">
        <ViewTab current={view} value="chat" onSelect={setView}>
          Chat
        </ViewTab>
        <ViewTab current={view} value="workspace" onSelect={setView}>
          Workspace
        </ViewTab>
      </div>

      <p className="min-w-0 flex-1 truncate px-1 text-sm text-muted">{title}</p>

      <BackendStatus />

      <IconButton
        label={activityOpen ? 'Close activity panel' : 'Open activity panel'}
        className={activityOpen ? 'bg-hover text-ink' : undefined}
        onClick={toggleActivity}
        aria-pressed={activityOpen}
      >
        <PanelRight className="size-4" />
      </IconButton>
    </header>
  )
}

function ViewTab({
  current,
  value,
  onSelect,
  children,
}: {
  current: AppView
  value: AppView
  onSelect: (view: AppView) => void
  children: string
}) {
  const selected = current === value
  return (
    <button
      type="button"
      role="tab"
      aria-selected={selected}
      onClick={() => onSelect(value)}
      className={cn(
        'rounded px-2.5 py-1 text-xs font-medium transition-colors',
        selected ? 'bg-raised text-ink' : 'text-muted hover:text-ink',
      )}
    >
      {children}
    </button>
  )
}
