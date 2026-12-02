import { AppLink } from '../ui/AppLink.tsx'
import { navigate } from '../../lib/routing.ts'
import { useRef, useState } from 'react'
import { DeleteProjectDialog } from './DeleteProjectDialog.tsx'
import { CreateProjectDialog } from './CreateProjectDialog.tsx'
import {
  MessageSquare,
  PanelLeft,
  PanelLeftClose,
  Pencil,
  Plus,
  Settings,
  Trash2,
  UserRound,
  LogOut,
} from 'lucide-react'
import { NavikLogo } from '../ui/NavikLogo.tsx'
import { useActiveConversation } from '../../hooks/useActiveConversation.ts'
import { cn } from '../../lib/cn.ts'
import { formatWhen } from '../../lib/format.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import { IconButton } from '../ui/IconButton.tsx'
import { NavSection } from './NavSection.tsx'
import { useAuthStore } from '../../store/useAuthStore.ts'

interface SidebarProps {
  compact: boolean
}

const sidebarTabs = ['Projects', 'Chats'] as const
const MIN_SIDEBAR_WIDTH = 200
const MAX_SIDEBAR_WIDTH = 400

export function Sidebar({ compact }: SidebarProps) {
  const [tab, setTab] = useState<(typeof sidebarTabs)[number]>('Projects')
  const [width, setWidth] = useState(272)
  const resizeDrag = useRef<{ pointerId: number; x: number; width: number } | null>(null)
  const [createProjectOpen, setCreateProjectOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; name: string } | null>(null)
  const deleteTrigger = useRef<HTMLButtonElement>(null)
  const hasDeleteDrafts = useAppStore(state => Boolean(deleteTarget && state.files.some(
    file => file.projectId === deleteTarget.id && file.unsaved,
  )))
  const projectTrigger = useRef<HTMLButtonElement>(null)
  const collapsed = useAppStore((state) => state.sidebarCollapsed)
  const mobileNavOpen = useAppStore((state) => state.mobileNavOpen)
  const allConversations = useAppStore((state) => state.conversations)
  const projects = useAppStore((state) => state.projects)
  const isLoading = useAppStore((state) => state.isLoading)
  const isCreating = useAppStore((state) => state.isCreating)
  const isSavingProject = useAppStore((state) => state.isSavingProject)
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const activeProjectName = projects.find(project => project.id === activeProjectId)?.name
  const conversations = allConversations.filter(chat => chat.projectId === (activeProjectId || null))
  const toggleSidebar = useAppStore((state) => state.toggleSidebar)
  const setMobileNavOpen = useAppStore((state) => state.setMobileNavOpen)
  const createChat = useAppStore((state) => state.createChat)
  const selectChat = useAppStore((state) => state.selectChat)
  const renameChat = useAppStore((state) => state.renameChat)
  const deleteChat = useAppStore((state) => state.deleteChat)
  const createProject = useAppStore((state) => state.createProject)
  const renameProject = useAppStore((state) => state.renameProject)
  const deleteProject = useAppStore((state) => state.deleteProject)
  const selectProject = useAppStore((state) => state.selectProject)
  const setSettingsOpen = useAppStore((state) => state.setSettingsOpen)
  const stopGeneration = useAppStore((state) => state.stopGeneration)
  const activeChat = useActiveConversation()
  const authUser = useAuthStore((state) => state.user)
  const logout = useAuthStore((state) => state.logout)

  const rail = !compact && collapsed
  const hiddenOffCanvas = compact && !mobileNavOpen
  const resizable = !compact && !rail

  function resize(nextWidth: number) {
    setWidth(Math.max(MIN_SIDEBAR_WIDTH, Math.min(nextWidth, MAX_SIDEBAR_WIDTH)))
  }

  return (
    <aside
      className={cn(
        'flex h-full shrink-0 flex-col border-r border-line bg-sidebar transition-transform duration-200 ease-out',
        compact ? 'fixed inset-y-0 left-0 z-40 w-[272px]' : 'relative',
        rail && 'w-[68px]',
        hiddenOffCanvas && '-translate-x-full',
      )}
      aria-label="Primary"
      style={resizable ? { width } : undefined}
    >
      {resizable && (
        <div
          role="separator"
          aria-label="Resize Projects and Chats sidebar"
          aria-orientation="vertical"
          aria-valuemin={MIN_SIDEBAR_WIDTH}
          aria-valuemax={MAX_SIDEBAR_WIDTH}
          aria-valuenow={width}
          tabIndex={0}
          className="absolute inset-y-0 -right-1 z-20 w-2 cursor-col-resize touch-none select-none outline-none before:pointer-events-none before:absolute before:inset-y-0 before:left-[3px] before:w-px hover:before:bg-accent focus-visible:before:bg-accent"
          onPointerDown={event => {
            if (!event.isPrimary || event.button !== 0) return
            event.currentTarget.setPointerCapture(event.pointerId)
            resizeDrag.current = { pointerId: event.pointerId, x: event.clientX, width }
          }}
          onPointerMove={event => {
            const drag = resizeDrag.current
            if (drag?.pointerId === event.pointerId) resize(drag.width + event.clientX - drag.x)
          }}
          onLostPointerCapture={() => { resizeDrag.current = null }}
          onKeyDown={event => {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
            event.preventDefault()
            resize(width + (event.key === 'ArrowRight' ? 16 : -16))
          }}
        />
      )}
      <div className={cn('flex h-12 items-center gap-2 border-b border-line', rail ? 'justify-center px-2' : 'px-3')}>
        <AppLink href="/" aria-label="Navik homepage" className="shrink-0 rounded"><NavikLogo variant={rail ? 'icon' : 'wordmark'} size={28} label="" /></AppLink>
        <IconButton
          className={rail ? '' : 'ml-auto'}
          label={compact ? 'Close sidebar' : rail ? 'Expand sidebar' : 'Collapse sidebar'}
          onClick={() => (compact ? setMobileNavOpen(false) : toggleSidebar())}
        >
          {rail ? <PanelLeft className="size-4" /> : <PanelLeftClose className="size-4" />}
        </IconButton>
      </div>

      {rail ? (
        <div className="flex-1" />
      ) : (
        <>
          <div role="tablist" aria-label="Sidebar" className="mx-3 mt-3 grid shrink-0 grid-cols-2 gap-1 rounded-lg border border-line p-1">
            {sidebarTabs.map(label => (
              <button key={label} type="button" role="tab" id={`sidebar-tab-${label}`}
                aria-controls={`sidebar-panel-${label}`} aria-selected={tab === label} tabIndex={tab === label ? 0 : -1}
                onClick={() => setTab(label)}
                onKeyDown={event => {
                  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
                  event.preventDefault()
                  const next = event.key === 'Home' ? 'Projects' : event.key === 'End' ? 'Chats'
                    : label === 'Projects' ? 'Chats' : 'Projects'
                  setTab(next)
                  document.getElementById(`sidebar-tab-${next}`)?.focus()
                }}
                className={cn('rounded-md px-2 py-1.5 text-sm font-medium',
                  tab === label ? 'bg-raised text-ink' : 'text-muted hover:bg-hover hover:text-ink')}>
                {label}
              </button>
            ))}
          </div>
          <div role="tabpanel" id="sidebar-panel-Chats" aria-labelledby="sidebar-tab-Chats"
            hidden={tab !== 'Chats'} className="min-h-0 flex-1 overflow-y-auto px-3 pb-4">
          <button type="button" onClick={() => void createChat()} disabled={isLoading || isCreating}
            className="mt-3 flex h-9 w-full items-center justify-center gap-2 rounded-md border border-line bg-raised text-sm text-ink hover:bg-hover disabled:opacity-50">
            <Plus className="size-4" /> New chat
          </button>
          <NavSection title={activeProjectName ?? 'Unassigned conversations'}>
            {isLoading && conversations.length === 0 ? (
              <p className="px-2 py-2 text-xs text-faint">Loading conversations…</p>
            ) : null}
            {!isLoading && conversations.length === 0 ? (
              <p className="px-2 py-2 text-xs text-faint">No conversations yet.</p>
            ) : null}
            {conversations.map((chat) => {
              const active = chat.id === activeChat?.id
              return (
                <div key={chat.id} className={cn('group flex min-w-0 items-center rounded-md', active && 'bg-hover')}>
                  <button
                    type="button"
                    onClick={() => void selectChat(chat.id)}
                    disabled={isLoading}
                    className={cn(
                      'flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1.5 text-left transition-colors disabled:opacity-60',
                      active ? 'text-ink' : 'text-muted hover:bg-hover hover:text-ink',
                    )}
                    aria-current={active ? 'page' : undefined}
                  >
                    <MessageSquare className="size-4 shrink-0" />
                    <span className="min-w-0 flex-1 truncate text-sm">{chat.title}</span>
                    <span className="shrink-0 text-[11px] text-faint">{formatWhen(chat.updatedAt)}</span>
                  </button>
                  <div className="flex shrink-0 pr-1 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                    <button
                      type="button"
                      aria-label={`Rename conversation ${chat.title}`}
                      title="Rename conversation"
                      className="inline-flex size-6 items-center justify-center rounded text-faint hover:bg-raised hover:text-ink"
                      onClick={() => {
                        const nextTitle = window.prompt('Rename conversation', chat.title)
                        if (nextTitle !== null) void renameChat(chat.id, nextTitle)
                      }}
                    >
                      <Pencil className="size-3" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete conversation ${chat.title}`}
                      title="Delete conversation"
                      className="inline-flex size-6 items-center justify-center rounded text-faint hover:bg-raised hover:text-rose-300"
                      onClick={() => {
                        if (window.confirm(`Delete "${chat.title}" and its messages?`)) {
                          void deleteChat(chat.id)
                        }
                      }}
                    >
                      <Trash2 className="size-3" />
                    </button>
                  </div>
                </div>
              )
            })}
          </NavSection>
          </div>
          <div role="tabpanel" id="sidebar-panel-Projects" aria-labelledby="sidebar-tab-Projects"
            hidden={tab !== 'Projects'} className="min-h-0 flex-1 overflow-y-auto px-3 pb-4">
          <NavSection
            title="Projects"
            action={
              <button
                type="button"
                aria-label="Create project"
                title="Create project"
                disabled={isLoading || isSavingProject}
                ref={projectTrigger}
                aria-haspopup="dialog"
                onClick={() => setCreateProjectOpen(true)}
                className="inline-flex size-6 items-center justify-center rounded text-faint hover:bg-hover hover:text-ink disabled:opacity-50"
              >
                <Plus className="size-3.5" />
              </button>
            }
          >
            {!isLoading && projects.length === 0 ? (
              <p className="px-2 py-2 text-xs text-faint">No projects yet. Add one to get started.</p>
            ) : null}
            {projects.map((project) => {
              const active = project.id === activeProjectId
              return (
                <div key={project.id} className={cn('group flex min-w-0 items-center rounded-md', active && 'bg-hover')}>
                  <button
                    type="button"
                    onClick={() => selectProject(project.id)}
                    className={cn(
                      'flex min-w-0 flex-1 flex-col rounded-md px-2 py-1.5 text-left transition-colors',
                      active ? 'text-ink' : 'text-muted hover:bg-hover hover:text-ink',
                    )}
                    aria-current={active ? 'page' : undefined}
                  >
                    <span className="truncate text-sm">{project.name}</span>
                    <span className="truncate text-[11px] text-faint">{project.description}</span>
                  </button>
                  <div className="flex shrink-0 pr-1 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                    <button
                      type="button"
                      aria-label={`Rename project ${project.name}`}
                      title="Edit project metadata"
                      className="inline-flex size-6 items-center justify-center rounded text-faint hover:bg-raised hover:text-ink"
                      onClick={() => {
                        const name = window.prompt('Project name', project.name)
                        if (name === null || !name.trim()) return
                        const description =
                          window.prompt('Project description', project.description) ?? project.description
                        void renameProject(project.id, name, description)
                      }}
                    >
                      <Pencil className="size-3" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete project ${project.name}`}
                      title="Delete project"
                      className="inline-flex size-6 items-center justify-center rounded text-faint hover:bg-raised hover:text-rose-300"
                      aria-haspopup="dialog"
                      onClick={event => {
                        deleteTrigger.current = event.currentTarget
                        setDeleteTarget(project)
                      }}
                    >
                      <Trash2 className="size-3" />
                    </button>
                  </div>
                </div>
              )
            })}
          </NavSection>
          </div>
        </>
      )}

      <div className={cn('mt-auto border-t border-line', rail ? 'p-2' : 'p-3')}>
        <button
          type="button"
          onClick={() => setSettingsOpen(true)}
          className={cn(
            'flex h-9 w-full items-center gap-2 rounded-md text-sm text-muted transition-colors hover:bg-hover hover:text-ink',
            rail ? 'justify-center' : 'px-2',
          )}
        >
          <Settings className="size-4 shrink-0" />
          {rail ? null : <span>Settings</span>}
        </button>
        <div className={cn('mt-1 flex items-center gap-2 rounded-md px-2 py-2', rail && 'justify-center px-0')}>
          <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-raised text-muted">
            <UserRound className="size-4" />
          </span>
          {rail ? null : (
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm text-ink">{authUser?.full_name || 'Account'}</span>
              <span className="block truncate text-xs text-faint">{authUser?.email || ''}</span>
            </span>
          )}
          {rail ? null : (
            <button type="button" aria-label="Log out" title="Log out"
              onClick={() => {
                stopGeneration()
                void logout().catch(() => undefined).finally(() => {
                  useAppStore.setState(useAppStore.getInitialState(), true)
                  navigate('/', true)
                })
              }}
              className="ml-auto rounded-md p-1.5 text-muted hover:bg-hover hover:text-ink">
              <LogOut className="size-4" />
            </button>
          )}
        </div>
      </div>
      <DeleteProjectDialog project={deleteTarget} hasDrafts={hasDeleteDrafts} onDelete={deleteProject} onClose={() => {
        setDeleteTarget(null)
        requestAnimationFrame(() => {
          const trigger = deleteTrigger.current
          const sidebarHidden = compact && !useAppStore.getState().mobileNavOpen
          if (sidebarHidden) document.getElementById('open-primary-sidebar')?.focus()
          else (trigger?.isConnected ? trigger : projectTrigger.current)?.focus()
        })
      }} />
      <CreateProjectDialog open={createProjectOpen} onCreate={createProject} onClose={() => {
        setCreateProjectOpen(false)
        requestAnimationFrame(() => {
          const sidebarHidden = compact && !useAppStore.getState().mobileNavOpen
          const trigger = sidebarHidden ? document.getElementById('open-primary-sidebar') : projectTrigger.current
          trigger?.focus()
        })
      }} />
    </aside>
  )
}
