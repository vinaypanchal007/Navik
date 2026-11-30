import { useEffect, useState } from 'react'
import type { editor as MonacoEditor, languages, Uri } from 'monaco-editor'
import Editor, { DiffEditor, type Monaco } from '@monaco-editor/react'
import '../../lib/setupMonaco.ts'
import { ApiRequestError, requestInlineCompletion } from '../../lib/api.ts'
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

export function EditPreview({ file, proposedContent, light, onApply }: {
  file: WorkspaceFile
  proposedContent: string
  light: boolean
  onApply: () => void
}) {
  const fontSize = useAppStore(state => state.editorFontSize)
  return <PanelBoundary>
    <DiffEditor original={file.content} modified={proposedContent} language={file.language}
      theme={light ? 'vs' : 'devpilot'} beforeMount={defineTheme}
      onMount={(editor, monaco) => {
        const modified = editor.getModifiedEditor()
        let acceptLine: number | undefined
        const subscription = editor.onDidUpdateDiff(() => {
          const first = editor.getLineChanges()?.[0]
          if (!first) return
          acceptLine = Math.max(1, first.modifiedStartLineNumber)
          modified.createDecorationsCollection([{
            range: new monaco.Range(acceptLine, 1, acceptLine, 1),
            options: { glyphMarginClassName: 'navik-apply-diff', glyphMarginHoverMessage: { value: 'Apply proposed edit' } },
          }])
          modified.revealLineInCenter(acceptLine)
          subscription.dispose()
        })
        modified.onMouseDown(event => {
          if (event.event.leftButton && event.target.type === monaco.editor.MouseTargetType.GUTTER_GLYPH_MARGIN
              && event.target.position?.lineNumber === acceptLine) onApply()
        })
      }}
      options={{
        readOnly: true, renderSideBySide: false, renderIndicators: false, glyphMargin: true,
        renderGutterMenu: false, renderMarginRevertIcon: false,
        automaticLayout: true, fontSize, wordWrap: 'on', minimap: { enabled: false },
      }} />
  </PanelBoundary>
}

export function CodeEditor({ file, light, onProblems, location, runtimeLine, aiSuggestions }: {
  file: WorkspaceFile | null
  light: boolean
  onProblems: (items: EditorProblem[]) => void
  location?: { line: number; column: number; endLine?: number }
  runtimeLine?: number
  aiSuggestions: boolean
}) {
  const [mounted, setMounted] = useState<{ editor: MonacoEditor.IStandaloneCodeEditor; monaco: Monaco; path: string }>()
  const path = file ? `${file.projectId}/${file.path}` : undefined
  const language = file?.language

  useEffect(() => {
    if (!aiSuggestions || !mounted || mounted.path !== path) return
    if (!language || ['plaintext', 'json', 'yaml', 'ini'].includes(language)) return
    const { editor, monaco } = mounted
    let pending: AbortController | undefined
    let retryAfter = 0
    const completions: languages.InlineCompletionsProvider = {
      debounceDelayMs: 650,
      async provideInlineCompletions(model, position, context, token) {
        if (model !== editor.getModel() || !editor.hasTextFocus() || token.isCancellationRequested) return
        const selection = editor.getSelection()
        if (!selection?.isEmpty() || context.selectedSuggestionInfo || Date.now() < retryAfter) return
        const { modelId, isSending } = useAppStore.getState()
        if (!modelId || isSending) return
        const offset = model.getOffsetAt(position)
        const before = model.getValueInRange(monaco.Range.fromPositions(model.getPositionAt(Math.max(0, offset - 2400)), position))
        if (!before.trim()) return
        const after = model.getValueInRange(monaco.Range.fromPositions(position, model.getPositionAt(offset + 800)))
        const version = model.getVersionId()
        pending?.abort()
        const controller = new AbortController()
        pending = controller
        const subscription = token.onCancellationRequested(() => controller.abort())
        try {
          const { completion } = await requestInlineCompletion({
            language: model.getLanguageId(), before, after, selected_model: modelId,
          }, controller.signal)
          const cursor = editor.getPosition()
          if (controller.signal.aborted || model.isDisposed() || model.getVersionId() !== version
              || !editor.hasTextFocus() || !cursor || !position.equals(cursor) || !completion) return
          return { items: [{ insertText: completion, range: monaco.Range.fromPositions(position) }] }
        } catch (error) {
          if (!controller.signal.aborted) {
            retryAfter = Date.now() + (error instanceof ApiRequestError && error.status === 429 ? 30_000 : 5_000)
          }
        } finally {
          subscription.dispose()
          if (pending === controller) pending = undefined
        }
      },
      disposeInlineCompletions() {},
    }
    const provider = monaco.languages.registerInlineCompletionsProvider(language, completions)
    return () => {
      pending?.abort()
      provider.dispose()
    }
  }, [aiSuggestions, language, mounted, path])

  useEffect(() => {
    if (runtimeLine === undefined || !mounted || mounted.path !== path) return
    const { editor, monaco } = mounted
    const model = editor.getModel()
    if (!model || runtimeLine > model.getLineCount()) return
    const highlight = editor.createDecorationsCollection([{
      range: new monaco.Range(runtimeLine, 1, runtimeLine, model.getLineMaxColumn(runtimeLine)),
      options: { isWholeLine: true, className: 'navik-runtime-error' },
    }])
    return () => highlight.clear()
  }, [mounted, path, runtimeLine])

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
          inlineSuggest: { enabled: aiSuggestions },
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
