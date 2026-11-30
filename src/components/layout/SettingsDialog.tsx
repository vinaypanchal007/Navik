import { NavikLogo } from '../ui/NavikLogo.tsx'
import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { useAppStore } from '../../store/useAppStore.ts'
import { useThemeStore } from '../../store/useThemeStore.ts'
import { IconButton } from '../ui/IconButton.tsx'

export function SettingsDialog() {
  const theme = useThemeStore(state => state.theme)
  const toggleTheme = useThemeStore(state => state.toggleTheme)
  const open = useAppStore((state) => state.settingsOpen)
  const setSettingsOpen = useAppStore((state) => state.setSettingsOpen)
  const modelId = useAppStore((state) => state.modelId)
  const models = useAppStore((state) => state.models)
  const modelLoadError = useAppStore((state) => state.modelLoadError)
  const setModelId = useAppStore((state) => state.setModelId)
  const editorFontSize = useAppStore((state) => state.editorFontSize)
  const setEditorFontSize = useAppStore((state) => state.setEditorFontSize)
  const enterToSend = useAppStore((state) => state.enterToSend)
  const setEnterToSend = useAppStore((state) => state.setEnterToSend)
  const workspaceMcpEnabled = useAppStore((state) => state.settings?.preferences.workspace_mcp_enabled)
  const setWorkspaceMcpEnabled = useAppStore((state) => state.setWorkspaceMcpEnabled)
  const [savingWorkspaceMcp, setSavingWorkspaceMcp] = useState(false)
  const [workspaceMcpError, setWorkspaceMcpError] = useState(false)
  const dialogRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    dialogRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSettingsOpen(false)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, setSettingsOpen])

  if (!open) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        className="absolute inset-0 bg-black/60"
        aria-label="Close settings"
        onClick={() => setSettingsOpen(false)}
      />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
        tabIndex={-1}
        className="animate-rise relative z-10 max-h-[calc(100dvh-2rem)] w-full max-w-md overflow-y-auto rounded-xl border border-line bg-panel shadow-2xl outline-none"
      >
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <h2 id="settings-title" className="flex items-center gap-1 text-sm font-medium">
            <NavikLogo size={24} label="" /> Navik settings
          </h2>
          <IconButton label="Close settings" onClick={() => setSettingsOpen(false)}>
            <X className="size-4" />
          </IconButton>
        </div>

        <div className="flex flex-col gap-5 px-4 py-4">
          <label className="flex items-center justify-between gap-3 text-sm text-muted">
            Appearance
            <select className="rounded-md border border-line bg-raised px-2 py-1 text-ink" value={theme}
              onChange={event => { if (event.target.value !== theme) toggleTheme() }}>
              <option value="light">Light</option>
              <option value="dark">Dark</option>
            </select>
          </label>
          <SettingRow label="Session" value="Local session" />

          <fieldset className="min-w-0">
            <legend className="text-xs text-faint">Model</legend>
            <div className="mt-2 flex flex-col gap-1">
              {models.map((model) => (
                <label
                  key={model.id}
                  className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 hover:bg-hover"
                >
                  <input
                    type="radio"
                    name="model"
                    className="mt-1 accent-accent-strong"
                    checked={modelId === model.id}
                    onChange={() => setModelId(model.id)}
                  />
                  <span>
                    <span className="block text-sm">{model.label}</span>
                    <span className="block text-xs text-faint">{model.detail}</span>
                  </span>
                </label>
              ))}
            </div>
            {models.length === 0 ? (
              <p className="mt-2 text-xs text-rose-200">{modelLoadError ?? 'No chat-capable models are available.'}</p>
            ) : null}
            <p className="mt-2 text-xs text-faint">Saved to the local Navik database.</p>
          </fieldset>

          <label className="block">
            <span className="flex items-center justify-between text-xs text-faint">
              Editor font size
              <span className="text-muted">{editorFontSize}px</span>
            </span>
            <input
              type="range"
              min={12}
              max={20}
              step={1}
              value={editorFontSize}
              onChange={(event) => setEditorFontSize(Number(event.target.value))}
              className="mt-2 w-full accent-accent-strong"
            />
          </label>

          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="accent-accent-strong"
              checked={enterToSend}
              onChange={(event) => setEnterToSend(event.target.checked)}
            />
            Enter sends a message
          </label>

          <fieldset className="space-y-2 border-t border-line pt-3">
            <legend className="sr-only">Workspace MCP connector</legend>
            <label className="flex items-center justify-between gap-3 text-sm">
              <span>Workspace MCP</span>
              <span className="flex items-center gap-2">
                <span className="text-xs text-muted">
                  {savingWorkspaceMcp ? 'Saving…' : workspaceMcpEnabled === undefined ? 'Loading…'
                    : workspaceMcpEnabled ? 'Enabled' : 'Disabled'}
                </span>
                <input
                  type="checkbox"
                  role="switch"
                  className="accent-accent-strong"
                  aria-label="Workspace MCP"
                  aria-describedby="workspace-mcp-description"
                  checked={workspaceMcpEnabled === true}
                  disabled={savingWorkspaceMcp || workspaceMcpEnabled === undefined}
                  onChange={async (event) => {
                    const enabled = event.target.checked
                    setSavingWorkspaceMcp(true)
                    setWorkspaceMcpError(false)
                    const saved = await setWorkspaceMcpEnabled(enabled)
                    setWorkspaceMcpError(!saved)
                    setSavingWorkspaceMcp(false)
                  }}
                />
              </span>
            </label>
            <p id="workspace-mcp-description" className="text-xs text-faint">
              Applies to the next project-backed Agent run. Supported tools:
            </p>
            <ul className="space-y-1 text-xs text-muted">
              <li><code>workspace_list_files</code></li>
              <li><code>workspace_read_file</code></li>
              <li><code>workspace_search_files</code></li>
            </ul>
            {workspaceMcpError && <p role="alert" className="text-xs text-rose-200">Workspace MCP preference could not be saved.</p>}
          </fieldset>
        </div>
      </div>
    </div>
  )
}

function SettingRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-3 text-sm">
      <span className="text-faint">{label}</span>
      <span>{value}</span>
    </div>
  )
}
