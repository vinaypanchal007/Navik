import { useEffect, useState } from 'react'
import type { editor as MonacoEditor, Uri } from 'monaco-editor'
import Editor, { type Monaco } from '@monaco-editor/react'
import '../../lib/setupMonaco.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import type { WorkspaceFile } from '../../types/index.ts'
import { PanelBoundary } from '../ui/PanelBoundary.tsx'

let themeReady = false

function defineTheme(monaco: Monaco) {
  if (themeReady) return
  monaco.editor.defineTheme('devpilot', {
    base: 'vs-dark',
    inherit: true,
    rules: [],
    colors: {
      'editor.background': '#161618',
      'editor.foreground': '#f2f2f4',
      'editorLineNumber.foreground': '#6f6f78',
      'editorLineNumber.activeForeground': '#9b9ba4',
      'editor.lineHighlightBackground': '#1c1c20',
      'editorCursor.foreground': '#8b9bff',
      'editor.selectionBackground': '#2c387888',
      'editorGutter.background': '#161618',
      'editorWidget.background': '#1c1c20',
      'editorIndentGuide.background1': '#2a2a30',
    },
  })
  themeReady = true
}

export interface EditorProblem {
  line: number
  column: number
  message: string
}

export function CodeEditor({ file, light, onProblems, location }: {
  file: WorkspaceFile | null
  light: boolean
  onProblems: (items: EditorProblem[]) => void
  location?: { line: number; column: number; endLine?: number }
}) {
  const [mounted, setMounted] = useState<{ editor: MonacoEditor.IStandaloneCodeEditor; monaco: Monaco; path: string }>()
  const path = file ? `${file.projectId}/${file.path}` : undefined

  useEffect(() => {
    if (!mounted || mounted.path !== path) return
    const model = mounted.editor.getModel()
    if (!model) return
    const { monaco } = mounted
    const { uri } = model
    function update() {
      onProblems(monaco.editor.getModelMarkers({ resource: uri }).map((marker: MonacoEditor.IMarker) => ({
        line: marker.startLineNumber,
        column: marker.startColumn,
        message: marker.message,
      })))
    }
    update()
    const subscription = monaco.editor.onDidChangeMarkers((resources: readonly Uri[]) => {
      if (resources.some(resource => resource.toString() === uri.toString())) update()
    })
    return () => subscription.dispose()
  }, [mounted, onProblems, path])

  useEffect(() => {
    if (!location || !mounted || mounted.path !== path) return
    const { editor, monaco } = mounted
    const model = editor.getModel()
    if (!model) return
    const start = model.validatePosition({ lineNumber: location.line, column: location.column })
    editor.setPosition(start)
    editor.revealLineInCenter(start.lineNumber)
    editor.focus()
    if (location.endLine === undefined) return
    const end = model.validatePosition({ lineNumber: location.endLine, column: 1 })
    const highlight = editor.createDecorationsCollection([{
      range: new monaco.Range(start.lineNumber, 1, end.lineNumber, model.getLineMaxColumn(end.lineNumber)),
      options: { isWholeLine: true, className: 'navik-source-highlight' },
    }])
    return () => highlight.clear()
  }, [location, mounted, path])
  const fontSize = useAppStore((state) => state.editorFontSize)
  const updateFileContent = useAppStore((state) => state.updateFileContent)
  const saveFile = useAppStore((state) => state.saveFile)

  if (!file) {
    return (
      <div className="flex h-full items-center justify-center px-6 text-sm text-faint">
        Select a file from the explorer.
      </div>
    )
  }

  return (
    <PanelBoundary>
      <Editor
        key={`${file.projectId}/${file.path}`}
        path={`${file.projectId}/${file.path}`}
        language={file.language}
        theme={light ? 'vs' : 'devpilot'}
        value={file.content}
        beforeMount={defineTheme}
        onChange={(value) => updateFileContent(file.id, value ?? '', file.projectId)}
        onMount={(editor, monaco) => {
          setMounted({ editor, monaco, path: `${file.projectId}/${file.path}` })
          editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => void saveFile(file.id))
        }}
        loading={<div className="flex h-full items-center justify-center text-sm text-faint">Loading editor…</div>}
        options={{
          fontSize,
          fontFamily: '"IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace',
          minimap: { enabled: false },
          scrollBeyondLastLine: false,
          automaticLayout: true,
          padding: { top: 12 },
          smoothScrolling: true,
          wordWrap: 'on',
          tabSize: 2,
          renderLineHighlight: 'line',
          overviewRulerLanes: 0,
          hideCursorInOverviewRuler: true,
          glyphMargin: false,
          lineNumbersMinChars: 3,
          scrollbar: { verticalScrollbarSize: 8, horizontalScrollbarSize: 8 },
        }}
      />
    </PanelBoundary>
  )
}
