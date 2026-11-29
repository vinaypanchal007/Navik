import { ChevronRight, FileCode, Folder, FolderOpen } from 'lucide-react'
import { cn } from '../../lib/cn.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import type { TreeItem } from '../../types/index.ts'

interface FileExplorerProps {
  onPicked?: () => void
}

export function FileExplorer({ onPicked }: FileExplorerProps) {
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const projects = useAppStore((state) => state.projects)
  const trees = useAppStore((state) => state.trees)
  const workspaceTrees = useAppStore((state) => state.workspaceTrees)
  const activeProjectTemplateId = useAppStore((state) => state.activeProjectTemplateId)
  const refreshWorkspace = useAppStore((state) => state.refreshWorkspace)
  const project = projects.find((item) => item.id === activeProjectId)
  const tree = workspaceTrees[activeProjectId] ?? trees[activeProjectTemplateId] ?? []

  return (
    <div className="flex h-full min-h-0 flex-col bg-sidebar">
      <div className="flex h-10 items-center border-b border-line px-3">
        <h2 className="truncate text-xs font-medium tracking-wide text-faint uppercase">Explorer</h2>
        <button
          type="button"
          onClick={() => void refreshWorkspace(activeProjectId)}
          className="ml-auto text-[10px] text-faint hover:text-ink"
        >
          Refresh
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        <p className="px-2 pb-1 text-xs text-muted">{project?.name}</p>
        <TreeRows items={tree} depth={0} onPicked={onPicked} />
      </div>
    </div>
  )
}

function TreeRows({
  items,
  depth,
  onPicked,
}: {
  items: TreeItem[]
  depth: number
  onPicked?: () => void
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
              <button
                type="button"
                onClick={() => toggleFolder(item.id)}
                className="flex w-full items-center gap-1 rounded-md py-1 pr-2 text-left text-sm text-muted hover:bg-hover hover:text-ink"
                style={{ paddingLeft: 8 + depth * 12 }}
                aria-expanded={open}
              >
                <ChevronRight className={cn('size-3.5 shrink-0 transition-transform', open && 'rotate-90')} />
                {open ? <FolderOpen className="size-4 shrink-0" /> : <Folder className="size-4 shrink-0" />}
                <span className="truncate">{item.name}</span>
              </button>
              {open && item.children ? (
                <TreeRows items={item.children} depth={depth + 1} onPicked={onPicked} />
              ) : null}
            </li>
          )
        }

        const selected = item.id === openFileId
        return (
          <li key={item.id}>
            <button
              type="button"
              onClick={() => {
                selectFile(item.id)
                onPicked?.()
              }}
              className={cn(
                'flex w-full items-center gap-1.5 rounded-md py-1 pr-2 text-left text-sm',
                selected ? 'bg-hover text-ink' : 'text-muted hover:bg-hover hover:text-ink',
              )}
              style={{ paddingLeft: 22 + depth * 12 }}
              aria-current={selected ? 'true' : undefined}
            >
              <FileCode className="size-4 shrink-0" />
              <span className="truncate">{item.name}</span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}
