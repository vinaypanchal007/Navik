import { NavikLogo } from '../ui/NavikLogo.tsx'
import { Menu, PanelRight } from 'lucide-react'
import { cn } from '../../lib/cn.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import { IconButton } from '../ui/IconButton.tsx'
import { BackendStatus } from './BackendStatus.tsx'

interface TopBarProps {
  compact: boolean
}

export function TopBar({ compact }: TopBarProps) {
  const activityOpen = useAppStore((state) => state.activityOpen)
  const toggleActivity = useAppStore((state) => state.toggleActivity)
  const setMobileNavOpen = useAppStore((state) => state.setMobileNavOpen)
  const projects = useAppStore((state) => state.projects)
  const activeProjectId = useAppStore((state) => state.activeProjectId)

  const project = projects.find((item) => item.id === activeProjectId)
  const title = project?.name ?? 'Workspace'

  return (
    <header className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-canvas px-3">
      {compact ? (
        <IconButton id="open-primary-sidebar" label="Open sidebar" onClick={() => setMobileNavOpen(true)}>
          <Menu className="size-4" />
        </IconButton>
      ) : null}

      <NavikLogo size={24} />

      <p className="min-w-0 flex-1 truncate px-1 text-sm text-muted">{title}</p>

      <BackendStatus />

      <IconButton
        label={activityOpen ? 'Close activity panel' : 'Open activity panel'}
        className={cn('w-auto gap-1.5 px-2', activityOpen && 'bg-hover text-ink')}
        onClick={toggleActivity}
        aria-pressed={activityOpen}
      >
        <PanelRight className="size-4" />
        <span className="hidden text-xs sm:inline">Activity</span>
      </IconButton>
    </header>
  )
}
