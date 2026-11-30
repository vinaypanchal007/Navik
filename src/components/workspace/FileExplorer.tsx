import { useState, type FormEvent } from 'react'
import { ChevronRight, FileCode, FilePlus, Folder, FolderOpen, FolderPlus, ListCollapse, PanelLeftClose, RefreshCw, Trash2 } from 'lucide-react'
import { cn } from '../../lib/cn.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import type { TreeItem } from '../../types/index.ts'
import { IconButton } from '../ui/IconButton.tsx'

interface FileExplorerProps {
  onPicked?: () => void
  onCollapse: () => void
}

export function FileExplorer({ onPicked, onCollapse }: FileExplorerProps) {
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const projects = useAppStore((state) => state.projects)
  const trees = useAppStore((state) => state.trees)
  const workspaceTrees = useAppStore((state) => state.workspaceTrees)
  const activeProjectTemplateId = useAppStore((state) => state.activeProjectTemplateId)
  const refreshWorkspace = useAppStore((state) => state.refreshWorkspace)
  const createEntry = useAppStore((state) => state.createWorkspaceEntry)
  const deleteEntry = useAppStore((state) => state.deleteEntry)
  const collapseFolders = useAppStore((state) => state.collapseFolders)
  const project = projects.find((item) => item.id === activeProjectId)
  const tree = workspaceTrees[activeProjectId] ?? trees[activeProjectTemplateId] ?? []
  const [folder, setFolder] = useState('')
  const [creation, setCreation] = useState<{ kind: 'file' | 'folder'; folder: string }>()
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function startCreation(kind: 'file' | 'folder', destination = folder) {
    setError('')
    setName('')
    setCreation({ kind, folder: destination })
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!creation || busy || !name.trim()) return
    const relative = name.trim().replaceAll('\\', '/')
    if (relative.split('/').some(part => !part || /[<>:"|?*]/.test(part) || /[. ]$/.test(part))
      || [...relative].some(character => character.charCodeAt(0) < 32)) {
      setError('Enter a valid name or relative path.')
      return
    }
    const { kind, folder: destination } = creation
    setBusy(true)
    setError('')
    try {
      await createEntry(destination ? `${destination}/${relative}` : relative, kind)
      setCreation(undefined)
      if (kind === 'file') onPicked?.()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not create the workspace item.')
    } finally {
      setBusy(false)
    }
  }

  async function remove(item: TreeItem) {
    if (busy) return
    const isFolder = item.kind === 'folder'
    const matches = (path: string) => path === item.id || (isFolder && path.startsWith(`${item.id}/`))
    const dirty = useAppStore.getState().files.some(file =>
      file.projectId === activeProjectId && matches(file.id) && file.unsaved)
    const target = isFolder ? `"${item.id}" and everything inside it` : `"${item.id}"`
    if (!window.confirm(`Delete ${target}?${dirty ? ' Unsaved changes will be lost.' : ''}`)) return
    setBusy(true)
    setError('')
    try {
      await deleteEntry(item.id, item.kind)
      setFolder(current => matches(current) ? '' : current)
      setCreation(current => current && matches(current.folder) ? undefined : current)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not delete the workspace item.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-sidebar">
      <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-line px-3">
        <h2 className="truncate text-xs font-medium tracking-wide text-faint uppercase">Explorer</h2>
        <IconButton label="Collapse Explorer" className="size-6 shrink-0" onClick={onCollapse}>
          <PanelLeftClose size={15} />
        </IconButton>
      </div>
      {project && (
        <div className="flex shrink-0 items-center gap-1 px-2 pt-1">
          <button type="button" title="Select project root" aria-current={!folder ? 'true' : undefined} onClick={() => setFolder('')}
            className="mr-auto min-w-0 truncate rounded px-1 text-left text-xs text-muted hover:bg-hover aria-current:text-ink">
            {project.name}
          </button>
          <IconButton label="New file" className="size-6" disabled={busy} onClick={() => startCreation('file')}><FilePlus size={15} /></IconButton>
          <IconButton label="New folder" className="size-6" disabled={busy} onClick={() => startCreation('folder')}><FolderPlus size={15} /></IconButton>
          <IconButton label="Refresh files" className="size-6" disabled={busy} onClick={() => void refreshWorkspace(activeProjectId)}><RefreshCw size={15} /></IconButton>
          <IconButton label="Collapse folders" className="size-6" onClick={collapseFolders}><ListCollapse size={15} /></IconButton>
        </div>
      )}
      {creation && (
        <form className="space-y-1 px-2 py-1" onSubmit={(event) => void create(event)}>
          <label htmlFor="workspace-entry-name" className="block truncate text-xs text-muted" title={creation.folder || project?.name}>
            New {creation.kind} in {creation.folder || project?.name}
          </label>
          <input key={`${creation.kind}:${creation.folder}`} id="workspace-entry-name" autoFocus className="w-full px-2 py-1 text-xs" value={name}
            disabled={busy} onChange={(event) => setName(event.target.value)} />
          <div className="flex gap-1">
            <button className="workspace-button text-xs" type="submit" disabled={busy || !name.trim()}>Create</button>
            <button className="workspace-button text-xs" type="button" disabled={busy} onClick={() => { setCreation(undefined); setError('') }}>Cancel</button>
          </div>
        </form>
      )}
      {error && <p role="alert" className="break-words px-2 py-1 text-xs text-rose-400">{error}</p>}
      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        <TreeRows items={tree} depth={0} onPicked={onPicked} folder={folder} onFolder={setFolder}
          onCreate={project ? startCreation : undefined}
          onDelete={workspaceTrees[activeProjectId] ? remove : undefined} busy={busy} />
      </div>
    </div>
  )
}

function TreeRows({
  items,
  depth,
  onPicked,
  folder,
  onFolder,
  onCreate,
  onDelete,
  busy,
}: {
  items: TreeItem[]
  depth: number
  onPicked?: () => void
  folder: string
  onFolder: (path: string) => void
  onCreate?: (kind: 'file' | 'folder', path: string) => void
  onDelete?: (item: TreeItem) => Promise<void>
  busy: boolean
}) {
  const expandedFolderIds = useAppStore((state) => state.expandedFolderIds)
  const toggleFolder = useAppStore((state) => state.toggleFolder)
  const selectFile = useAppStore((state) => state.selectFile)
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const openFileId = useAppStore((state) => state.openFileByProject[activeProjectId])

  return (
    <ul className="flex flex-col">
      {items.map((item) => {
        if (item.kind === 'folder') {
          const open = expandedFolderIds.includes(item.id)
          return (
            <li key={item.id}>
              <div className="group flex min-w-0 items-center rounded-md hover:bg-hover">
                <button
                  type="button"
                  onClick={() => { onFolder(item.id); toggleFolder(item.id) }}
                  className={cn('flex min-w-0 flex-1 items-center gap-1 rounded-md py-1 pr-2 text-left leading-4 hover:text-ink',
                    folder === item.id ? 'text-ink' : 'text-muted')}
                  style={{ paddingLeft: 8 + depth * 12 }}
                  aria-expanded={open}
                  title={item.name}
                >
                  <ChevronRight className={cn('size-3.5 shrink-0 transition-transform', open && 'rotate-90')} />
                  {open ? <FolderOpen className="size-4 shrink-0" /> : <Folder className="size-4 shrink-0" />}
                  <span className="truncate text-xs leading-4">{item.name}</span>
                </button>
                <div className="flex shrink-0 pointer-fine:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100">
                  {onCreate && <>
                    <IconButton label={`New file in ${item.id}`} className="size-6" disabled={busy}
                      onClick={() => { onFolder(item.id); onCreate('file', item.id) }}><FilePlus size={14} /></IconButton>
                    <IconButton label={`New folder in ${item.id}`} className="size-6" disabled={busy}
                      onClick={() => { onFolder(item.id); onCreate('folder', item.id) }}><FolderPlus size={14} /></IconButton>
                  </>}
                  {onDelete && <IconButton label={`Delete folder ${item.id}`} className="size-6" disabled={busy}
                    onClick={() => void onDelete(item)}><Trash2 size={14} /></IconButton>}
                </div>
              </div>
              {open && item.children ? (
                <TreeRows items={item.children} depth={depth + 1} onPicked={onPicked} folder={folder}
                  onFolder={onFolder} onCreate={onCreate} onDelete={onDelete} busy={busy} />
              ) : null}
            </li>
          )
        }

        const selected = item.id === openFileId
        return (
          <li key={item.id} className="group flex min-w-0 items-center rounded-md hover:bg-hover">
            <button
              type="button"
              onClick={() => {
                onFolder(item.id.split('/').slice(0, -1).join('/'))
                void selectFile(item.id)
                onPicked?.()
              }}
              className={cn(
                'flex min-w-0 flex-1 items-center gap-1.5 rounded-md py-1 pr-2 text-left leading-4 hover:text-ink',
                selected ? 'text-ink' : 'text-muted',
              )}
              style={{ paddingLeft: 22 + depth * 12 }}
              aria-current={selected ? 'true' : undefined}
            >
              <FileCode className="size-4 shrink-0" />
              <span className="truncate text-xs leading-4" title={item.name}>{item.name}</span>
            </button>
            {onDelete && (
              <IconButton label={`Delete ${item.id}`} className="size-6 pointer-fine:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
                disabled={busy} onClick={() => void onDelete(item)}><Trash2 size={14} /></IconButton>
            )}
          </li>
        )
      })}
    </ul>
  )
}
