import { lazy, Suspense, useCallback, useMemo, useRef, useState } from 'react'
import { Bug, Files, Moon, NotebookPen, PanelBottom, Play, Sun, TerminalSquare, X } from 'lucide-react'
import { useAppStore } from '../../store/useAppStore.ts'
import { useThemeStore } from '../../store/useThemeStore.ts'
import { useAuthStore } from '../../store/useAuthStore.ts'
import { IconButton } from '../ui/IconButton.tsx'
import { FileExplorer } from './FileExplorer.tsx'
import { ProjectMemoryPanel } from './ProjectMemoryPanel.tsx'
import { TerminalPanel, type TerminalControls } from '../terminal/TerminalPanel.tsx'
import { DebugPanel, type DebugControls } from '../terminal/DebugPanel.tsx'
import { PreviewPanel, type PreviewControls } from './PreviewPanel.tsx'
import { WorkspaceDock, type DockMode, type DockTab } from './WorkspaceDock.tsx'
import { exportProjectZip } from '../../lib/api.ts'
import { downloadBlob, saveEditorFile } from '../../lib/localExport.ts'
import type { TerminalExecution } from '../../lib/api.ts'
import type { EditorProblem } from '../editor/CodeEditor.tsx'
import type { TreeItem } from '../../types/index.ts'
import './workspace.css'


const CodeEditor = lazy(() =>
  import('../editor/CodeEditor.tsx').then((module) => ({ default: module.CodeEditor })),
)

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
  const [side, setSide] = useState<'explorer' | 'debug' | 'memory' | null>(() =>
    window.matchMedia('(min-width: 768px)').matches ? 'explorer' : null)
  const [tab, setTab] = useState<DockTab>('Terminal')
  const [mode, setMode] = useState<DockMode>('normal')
  const light = useThemeStore(state => state.theme === 'light')
  const toggleTheme = useThemeStore(state => state.toggleTheme)
  const [sidebar, setSidebar] = useState<HTMLElement | null>(null)
  const [notice, setNotice] = useState('')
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
      terminal.current?.runFile()
    }
  }

  const diagnosticsId = file?.id
  const updateProblems = useCallback((items: EditorProblem[]) => {
    if (diagnosticsId) setDiagnostics({ id: diagnosticsId, items })
  }, [diagnosticsId])
  const problems = diagnostics?.id === file?.id ? diagnostics?.items ?? [] : []

  return <div className="navik-workspace relative flex h-full min-h-0 min-w-0 bg-canvas text-ink"
    data-theme={light ? 'light' : 'dark'}>
    <nav aria-label="Workspace activity" className="z-20 flex w-10 shrink-0 flex-col items-center gap-1 border-r border-line bg-sidebar py-1">
      <IconButton label="Explorer" aria-pressed={side === 'explorer'}
        onClick={() => setSide(current => current === 'explorer' ? null : 'explorer')}><Files size={18} /></IconButton>
      <IconButton label="Run and Debug" aria-pressed={side === 'debug'}
        onClick={() => setSide(current => current === 'debug' ? null : 'debug')}><Bug size={18} /></IconButton>
      {project && <IconButton label="Project Memory" aria-pressed={side === 'memory'}
        onClick={() => setSide(current => current === 'memory' ? null : 'memory')}><NotebookPen size={18} /></IconButton>}
      <IconButton label="Terminal" aria-pressed={tab === 'Terminal' && mode !== 'closed'}
        onClick={() => open('Terminal')}><TerminalSquare size={18} /></IconButton>
      <IconButton label={light ? 'Use dark workspace theme' : 'Use light workspace theme'}
        className="mt-auto" onClick={toggleTheme}>{light ? <Moon size={17} /> : <Sun size={17} />}</IconButton>
    </nav>
    {side && <aside aria-label={side === 'explorer' ? 'File explorer' : side === 'memory' ? 'Project Memory' : 'Run and Debug'}
      className={`absolute inset-y-0 left-10 z-10 max-w-[calc(100%-2.5rem)] overflow-auto border-r border-line bg-sidebar shadow-lg md:relative md:left-0 md:shrink-0 md:shadow-none ${side === 'memory' ? 'w-72' : 'w-52'}`}>
      {side === 'explorer' ? <FileExplorer onPicked={() => {
        if (window.matchMedia('(max-width: 767px)').matches) setSide(null)
      }} /> : side === 'memory' && project ? <ProjectMemoryPanel projectId={projectId} />
        : project ? <div ref={setSidebar} /> : <p className="p-3 text-xs text-muted">Open a project to debug.</p>}
    </aside>}
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div aria-label="Editor actions" className="flex min-h-10 shrink-0 flex-wrap items-center gap-1 border-b border-line bg-sidebar px-2 py-1 text-xs">
        <span className="mr-auto min-w-0 truncate text-muted" title={file?.path}>{file?.name ?? project?.name ?? 'Workspace'}{file?.unsaved ? ' •' : ''}</span>
        {file && <>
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
          <CodeEditor file={file ?? null} light={light} onProblems={updateProblems} location={editorLocation} />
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
          Terminal: project ? <TerminalPanel project={projectId} controls={terminal} onExecution={setExecution}
            activePath={file?.path} savedPaths={savedPaths}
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
