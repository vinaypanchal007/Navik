import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Bug, Files, Moon, NotebookPen, PanelBottom, PanelLeftClose, Play, Plus, Sun, TerminalSquare, X } from 'lucide-react'
import { useAppStore } from '../../store/useAppStore.ts'
import { useThemeStore } from '../../store/useThemeStore.ts'
import { useAuthStore } from '../../store/useAuthStore.ts'
import { IconButton } from '../ui/IconButton.tsx'
import { FileExplorer } from './FileExplorer.tsx'
import { ProjectMemoryPanel } from './ProjectMemoryPanel.tsx'
import type { TerminalControls } from '../terminal/TerminalPanel.tsx'
import { TerminalTabs } from '../terminal/TerminalTabs.tsx'
import { DebugPanel, type DebugControls } from '../terminal/DebugPanel.tsx'
import { PreviewPanel, type PreviewControls } from './PreviewPanel.tsx'
import { WorkspaceDock, type DockMode, type DockTab } from './WorkspaceDock.tsx'
import { exportProjectZip } from '../../lib/api.ts'
import { downloadBlob, saveEditorFile } from '../../lib/localExport.ts'
import { runtimeProblem } from '../../lib/runtimeProblem.ts'
import type { TerminalExecution } from '../../lib/api.ts'
import type { EditorProblem } from '../editor/CodeEditor.tsx'
import type { TreeItem } from '../../types/index.ts'
import './workspace.css'


const CodeEditor = lazy(() =>
  import('../editor/CodeEditor.tsx').then((module) => ({ default: module.CodeEditor })),
)
const EditPreview = lazy(() =>
  import('../editor/CodeEditor.tsx').then(module => ({ default: module.EditPreview })),
)
const MIN_EXPLORER_WIDTH = 176
const MAX_EXPLORER_WIDTH = 520

function workspacePaths(items: TreeItem[]): string[] {
  return items.flatMap(item => item.kind === 'folder' ? workspacePaths(item.children ?? []) : [item.id])
}

export function WorkspaceView() {
  const projectId = useAppStore(state => state.activeProjectId)
  const userId = useAuthStore(state => state.user?.id)
  return <ProjectWorkspace key={JSON.stringify([userId, projectId])} projectId={projectId} />
}

function ProjectWorkspace({ projectId }: { projectId: string }) {
  const files = useAppStore(state => state.files)
  const tree = useAppStore(state => state.workspaceTrees[projectId])
  const project = useAppStore(state => state.projects.find(item => item.id === projectId))
  const openFileId = useAppStore(state => state.openFileByProject[projectId])
  const citation = useAppStore(state => state.citationLocation)
  const closeFile = useAppStore(state => state.closeFile)
  const saveFile = useAppStore(state => state.saveFile)
  const file = files.find(item => item.id === openFileId && item.projectId === projectId)
  const approval = useAppStore(state => state.pendingAgentApprovals.find(item =>
    !item.validation && item.projectId === projectId && item.path === file?.path && item.proposedContent !== undefined,
  ))
  const processingApproval = useAppStore(state => Boolean(approval && state.processingApprovalIds.includes(approval.approvalId)))
  const approveAgentEdit = useAppStore(state => state.approveAgentEdit)
  const rejectAgentEdit = useAppStore(state => state.rejectAgentEdit)
  const previewEdit = Boolean(file && approval && !file.unsaved && file.contentHash === approval.expectedHash)
  const [side, setSide] = useState<'explorer' | 'debug' | 'memory' | null>(() =>
    window.matchMedia('(min-width: 768px)').matches ? 'explorer' : null)
  const [explorerWidth, setExplorerWidth] = useState(208)
  const [explorerMaximum, setExplorerMaximum] = useState(MAX_EXPLORER_WIDTH)
  const workspace = useRef<HTMLDivElement>(null)
  const explorerDrag = useRef<{ pointerId: number; x: number; width: number } | undefined>(undefined)
  const visibleExplorerWidth = Math.min(explorerWidth, explorerMaximum)
  useEffect(() => {
    const container = workspace.current
    if (!container) return
    const observer = new ResizeObserver(() => {
      setExplorerMaximum(Math.max(MIN_EXPLORER_WIDTH, Math.min(MAX_EXPLORER_WIDTH, Math.floor(container.clientWidth * 0.55))))
    })
    observer.observe(container)
    return () => observer.disconnect()
  }, [])

  function resizeExplorer(width: number) {
    setExplorerWidth(Math.max(MIN_EXPLORER_WIDTH, Math.min(width, explorerMaximum)))
  }
  const [tab, setTab] = useState<DockTab>('Terminal')
  const [mode, setMode] = useState<DockMode>('normal')
  const light = useThemeStore(state => state.theme === 'light')
  const toggleTheme = useThemeStore(state => state.toggleTheme)
  const [sidebar, setSidebar] = useState<HTMLElement | null>(null)
  const [notice, setNotice] = useState('')
  const [aiSuggestions, setAiSuggestions] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [execution, setExecution] = useState<TerminalExecution>()
  const [diagnostics, setDiagnostics] = useState<{ id: string; items: EditorProblem[] }>()
  const [location, setLocation] = useState<{ fileId: string; line: number; column: number }>()
  const editorLocation = useMemo(() => {
    if (citation?.project_id === projectId && citation.path === file?.id) {
      return { line: citation.start_line, endLine: citation.end_line, column: 1 }
    }
    return location?.fileId === file?.id ? location : undefined
  }, [citation, file?.id, location, projectId])
  const terminal = useRef<TerminalControls>(null)
  const preview = useRef<PreviewControls>(null)
  const debuggerControls = useRef<DebugControls>(null)
  const panelToggle = useRef<HTMLButtonElement>(null)
  const isWebsite = /\.html?$/i.test(file?.path ?? '')
  const savedPaths = [...new Set([
    ...workspacePaths(tree ?? []),
    ...files.filter(item => item.projectId === projectId && item.contentHash).map(item => item.path),
  ])]
  const failure = runtimeProblem(execution, savedPaths)
  const runtimeLine = !file?.unsaved && failure?.path === file?.path ? failure?.line : undefined

  async function openRuntimeProblem(path: string, line: number) {
    if (mode === 'maximized') setMode('normal')
    const store = useAppStore.getState()
    if (path !== file?.id) await store.selectFile(path)
    if (useAppStore.getState().activeProjectId !== projectId) return
    useAppStore.setState({ citationLocation: undefined })
    setLocation({ fileId: path, line, column: 1 })
  }

  const open = useCallback((next: DockTab) => {
    setTab(next)
    setMode(current => current === 'closed' || current === 'collapsed' ? 'normal' : current)
  }, [])
  const openConsole = useCallback(() => open('Debug Console'), [open])
  const changeMode = (next: DockMode) => {
    setMode(next)
    if (next === 'closed') panelToggle.current?.focus()
  }

  async function downloadProject() {
    if (!project || exporting) return
    setExporting(true)
    try {
      const archive = await exportProjectZip(projectId)
      downloadBlob(archive, `${project.name.replace(/[<>:"/\\|?*]/g, '_')}.zip`)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not download the project.')
    } finally {
      setExporting(false)
    }
  }

  function run(debug: boolean) {
    setNotice('')
    if (!project || !file) {
      setNotice('Open a saved workspace file first.')
      return
    }
    if (debug && !file.path.endsWith('.py')) {
      setNotice('Debug supports saved Python (.py) files.')
      return
    }
    if (file.unsaved || !file.contentHash) {
      setNotice('Save the file before running or debugging it.')
      return
    }
    if (debug) {
      setSide('debug')
      openConsole()
      debuggerControls.current?.start(file.path)
    } else if (isWebsite) {
      open('Ports')
      preview.current?.startWebsite(file.path)
    } else {
      open('Terminal')
      if (terminal.current) terminal.current.runFile()
      else setNotice('Use + to open a terminal before running this file.')
    }
  }

  const diagnosticsId = file?.id
  const updateProblems = useCallback((items: EditorProblem[]) => {
    if (diagnosticsId) setDiagnostics({ id: diagnosticsId, items })
  }, [diagnosticsId])
  const problems = diagnostics?.id === file?.id ? diagnostics?.items ?? [] : []
  const sideTitle = side === 'memory' ? 'Project Memory' : 'Run and Debug'

  function collapseSide() {
    setSide(null)
    document.getElementById(`workspace-toggle-${side}`)?.focus()
  }

  return <div ref={workspace} className="navik-workspace relative flex h-full min-h-0 min-w-0 bg-canvas text-ink"
    data-theme={light ? 'light' : 'dark'}>
    <nav aria-label="Workspace activity" className="z-20 flex w-10 shrink-0 flex-col items-center gap-1 border-r border-line bg-sidebar py-1">
      <IconButton id="workspace-toggle-explorer" label="Explorer" aria-pressed={side === 'explorer'} aria-controls="workspace-explorer"
        onClick={() => setSide(current => current === 'explorer' ? null : 'explorer')}><Files size={18} /></IconButton>
      <IconButton id="workspace-toggle-debug" label="Run and Debug" aria-pressed={side === 'debug'}
        onClick={() => setSide(current => current === 'debug' ? null : 'debug')}><Bug size={18} /></IconButton>
      {project && <IconButton id="workspace-toggle-memory" label="Project Memory" aria-pressed={side === 'memory'}
        onClick={() => setSide(current => current === 'memory' ? null : 'memory')}><NotebookPen size={18} /></IconButton>}
      <IconButton label="Terminal" aria-pressed={tab === 'Terminal' && mode !== 'closed'}
        onClick={() => open('Terminal')}><TerminalSquare size={18} /></IconButton>
      <IconButton label={light ? 'Use dark workspace theme' : 'Use light workspace theme'}
        className="mt-auto" onClick={toggleTheme}>{light ? <Moon size={17} /> : <Sun size={17} />}</IconButton>
    </nav>
    <aside id="workspace-explorer" aria-label="File explorer" hidden={side !== 'explorer'}
      className="absolute inset-y-0 left-10 z-10 max-w-[calc(100%-2.5rem)] border-r border-line bg-sidebar shadow-lg md:relative md:left-0 md:shrink-0 md:shadow-none"
      style={{ width: visibleExplorerWidth }}>
      <FileExplorer onCollapse={collapseSide} onPicked={() => {
        if (window.matchMedia('(max-width: 767px)').matches) setSide(null)
      }} />
      <div role="separator" aria-label="Explorer width" aria-orientation="vertical"
        aria-valuemin={MIN_EXPLORER_WIDTH} aria-valuemax={explorerMaximum} aria-valuenow={visibleExplorerWidth} tabIndex={0}
        className="absolute inset-y-0 -right-1 z-20 hidden w-2 cursor-col-resize touch-none select-none hover:bg-accent/50 focus-visible:bg-accent/50 md:block"
        onPointerDown={event => {
          if (event.button !== 0) return
          event.currentTarget.focus()
          event.currentTarget.setPointerCapture(event.pointerId)
          explorerDrag.current = { pointerId: event.pointerId, x: event.clientX, width: visibleExplorerWidth }
        }}
        onPointerMove={event => {
          const drag = explorerDrag.current
          if (drag?.pointerId === event.pointerId) resizeExplorer(drag.width + event.clientX - drag.x)
        }}
        onLostPointerCapture={() => { explorerDrag.current = undefined }}
        onKeyDown={event => {
          if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
          event.preventDefault()
          resizeExplorer(visibleExplorerWidth + (event.key === 'ArrowRight' ? 16 : -16))
        }} />
    </aside>
    {(side === 'memory' || side === 'debug') && <aside aria-label={sideTitle}
      className={`absolute inset-y-0 left-10 z-10 max-w-[calc(100%-2.5rem)] overflow-auto border-r border-line bg-sidebar shadow-lg md:relative md:left-0 md:shrink-0 md:shadow-none ${side === 'memory' ? 'w-72' : 'w-52'}`}>
      <div className="flex h-10 items-center justify-between gap-2 border-b border-line px-3">
        <h2 className="truncate text-xs font-medium tracking-wide text-faint uppercase">{sideTitle}</h2>
        <IconButton label={`Collapse ${sideTitle}`} className="size-6 shrink-0" onClick={collapseSide}>
          <PanelLeftClose size={15} />
        </IconButton>
      </div>
      {side === 'memory' && project ? <ProjectMemoryPanel projectId={projectId} />
        : project ? <div ref={setSidebar} /> : <p className="p-3 text-xs text-muted">Open a project to debug.</p>}
    </aside>}
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div aria-label="Editor actions" className="flex min-h-10 shrink-0 flex-wrap items-center gap-1 border-b border-line bg-sidebar px-2 py-1 text-xs">
        <span className="mr-auto min-w-0 truncate text-muted" title={file?.path}>{file?.name ?? project?.name ?? 'Workspace'}{file?.unsaved ? ' •' : ''}</span>
        {file && <>
          <button className="workspace-button" type="button" aria-pressed={aiSuggestions}
            title="Send nearby code to the configured AI provider for inline suggestions"
            onClick={() => {
              setAiSuggestions(!aiSuggestions)
              setNotice(aiSuggestions ? '' : 'Inline AI is on. Nearby code is sent to the configured AI provider. Press Tab to accept a suggestion.')
            }}>Inline AI {aiSuggestions ? 'on' : 'off'}</button>
          <IconButton label={`Close ${file.name}`} className="size-6" onClick={closeFile}><X size={13} /></IconButton>
          <button className="workspace-button" type="button" onClick={() => void saveFile(file.id)} disabled={!file.unsaved}>Save</button>
          <button className="workspace-button" type="button" onClick={() => {
            void saveEditorFile(file.name, file.content).catch(() => setNotice('Could not save the file to your computer.'))
          }}>Save to computer…</button>
        </>}
        {project && <button className="workspace-button" type="button" disabled={exporting}
          onClick={() => void downloadProject()}>{exporting ? 'Preparing ZIP…' : 'Download project ZIP'}</button>}
        <button className="workspace-button" type="button" onClick={() => run(false)}><Play size={14} /> {isWebsite ? 'Preview' : 'Run'}</button>
        <button className="workspace-button" type="button" onClick={() => run(true)}><Bug size={14} /> Debug</button>
        <button ref={panelToggle} className="workspace-button" type="button" title={mode === 'closed' ? 'Open bottom panel' : 'Close bottom panel'}
          aria-label={mode === 'closed' ? 'Open bottom panel' : 'Close bottom panel'}
          onClick={() => mode === 'closed' ? open(tab) : changeMode('closed')}><PanelBottom size={15} /></button>
      </div>
      {notice && <p role="status" className="shrink-0 border-b border-line px-3 py-1 text-xs text-muted">{notice}</p>}
      <section id="workspace-source" hidden={mode === 'maximized'} className="min-h-0 min-w-0 flex-1" aria-label="Code editor">
        <Suspense fallback={<div className="p-3 text-xs text-muted">Loading editor…</div>}>
          {file && approval && previewEdit ? (
            <div className="flex h-full min-h-0 flex-col">
              <div className="flex shrink-0 items-center gap-2 border-b border-line bg-sidebar px-3 py-1.5 text-xs">
                <span className="mr-auto text-muted">Navik proposed an edit</span>
                <button type="button" className="workspace-button" disabled={processingApproval}
                  onClick={() => void approveAgentEdit(approval.approvalId)}>
                  <Plus size={16} className="text-emerald-400" /> {processingApproval ? 'Applying…' : 'Apply edit'}
                </button>
                <IconButton label="Reject proposed edit" className="size-7" disabled={processingApproval}
                  onClick={() => void rejectAgentEdit(approval.approvalId)}><X size={14} /></IconButton>
              </div>
              <div className="min-h-0 flex-1">
                <EditPreview key={approval.approvalId} file={file} proposedContent={approval.proposedContent!} light={light}
                  onApply={() => void approveAgentEdit(approval.approvalId)} />
              </div>
            </div>
          ) : <CodeEditor file={file ?? null} light={light} onProblems={updateProblems} location={editorLocation}
            runtimeLine={runtimeLine} aiSuggestions={aiSuggestions} />}
        </Suspense>
      </section>
      <WorkspaceDock tab={tab} mode={mode} setMode={changeMode} open={open}>
        {{
          Problems: <div className="space-y-1 p-3 text-xs">
            {!problems.length && <p className="text-muted">{file ? 'No Monaco diagnostics for the open file.' : 'Open a file to see Monaco diagnostics.'}</p>}
            {problems.map((item, index) => <button key={index} type="button" className="workspace-button block text-left" onClick={() => {
              if (!file) return
              if (mode === 'maximized') setMode('normal')
              useAppStore.setState({ citationLocation: undefined })
              setLocation({ fileId: file.id, line: item.line, column: item.column })
            }}>{file?.name}:{item.line}:{item.column} · {item.message}</button>)}
          </div>,
          Output: <div className="p-3 text-xs">
            {execution ? <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 font-mono">
              <dt>Runtime</dt><dd>{execution.runtime_id}</dd>
              <dt>Status</dt><dd>{execution.status}</dd>
              <dt>Directory</dt><dd>{execution.working_directory}</dd>
              <dt>Duration</dt><dd>{execution.duration_ms == null ? '—' : `${execution.duration_ms} ms`}</dd>
              <dt>Execution ID</dt><dd className="break-all">{execution.id}</dd>
            </dl> : <p className="text-muted">No sandbox execution selected.</p>}
          </div>,
          Terminal: project ? <TerminalTabs project={projectId} controls={terminal} onExecution={setExecution}
            activePath={file?.path} savedPaths={savedPaths} onRuntimeProblem={(path, line) => void openRuntimeProblem(path, line)}
            unsavedPaths={files.filter(item => item.projectId === projectId && item.unsaved).map(item => item.path)} />
            : <p className="p-3 text-xs text-muted">Open a project to run a sandbox command.</p>,
          'Debug Console': project ? <DebugPanel projectId={projectId} sidebar={sidebar} controls={debuggerControls}
            openConsole={openConsole} isDirty={path => files.some(item => item.projectId === projectId && item.path === path && item.unsaved)} />
            : <p className="p-3 text-xs text-muted">Open a project to debug a Python script.</p>,
          Ports: project ? <PreviewPanel projectId={projectId} controls={preview} /> : <p className="p-3 text-xs text-muted">Open a project to start a preview.</p>,
        }}
      </WorkspaceDock>

    </div>
  </div>
}
