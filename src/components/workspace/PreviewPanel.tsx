import { parseCommandLine } from '../../lib/commandLine.ts'
import { useEffect, useImperativeHandle, useState, type Ref } from 'react'
import { projectPreview, type ProjectPreview } from '../../lib/api.ts'

export interface PreviewControls {
  startWebsite: (path: string) => void
}

export function PreviewPanel({ projectId, controls }: { projectId: string; controls: Ref<PreviewControls> }) {
  const [preview, setPreview] = useState<ProjectPreview>()
  const [args, setArgs] = useState('')
  const [port, setPort] = useState('8000')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [statusError, setStatusError] = useState('')
  const [websiteEntry, setWebsiteEntry] = useState('')

  useEffect(() => {
    if (busy) return
    let active = true
    let timer: number
    async function refresh() {
      try {
        const result = await projectPreview(projectId)
        if (active) {
          setPreview(result)
          setStatusError('')
        }
      } catch (failure) {
        if (active) setStatusError(failure instanceof Error ? failure.message : 'Could not load preview status.')
      } finally {
        if (active) timer = window.setTimeout(refresh, 2000)
      }
    }
    void refresh()
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [busy, projectId])

  const running = preview?.status === 'starting' || preview?.status === 'ready' || preview?.status === 'stopping'

  async function changePreview(stop: boolean, website = false) {
    setBusy(true)
    setError('')
    try {
      if (stop) {
        setPreview(await projectPreview(projectId, 'stop'))
      } else {
        const [runtime, ...parsed] = parseCommandLine((website ? '' : args) || `python -m http.server ${port} --bind 127.0.0.1`)
        if (runtime !== 'python' || !parsed.length) throw new Error('Enter a Python preview command.')
        setPreview(await projectPreview(projectId, { arguments: parsed, port: Number(port) }))
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Preview request failed.')
    } finally {
      setBusy(false)
    }
  }

  useImperativeHandle(controls, () => ({
    startWebsite(path) {
      setWebsiteEntry(path)
      if (!running && !busy) void changePreview(false, true)
    },
  }))

  return (
    <form aria-label="Application preview" className="p-3 text-xs"
      onSubmit={event => {
        event.preventDefault()
        setWebsiteEntry('')
        void changePreview(false)
      }}>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2">Runtime <select aria-label="Preview runtime"><option>Python</option></select></label>
        <input aria-label="Preview command" placeholder={`python -m http.server ${port} --bind 127.0.0.1`} className="min-w-32 flex-1 rounded border border-line px-2 py-1"
          value={args} onChange={event => setArgs(event.target.value)} disabled={running || busy} />
        <input aria-label="Preview port" className="w-20 rounded border border-line px-2 py-1"
          type="number" min="1024" max="65535" value={port} onChange={event => setPort(event.target.value)}
          disabled={running || busy} required />
        <button type="submit" className="rounded border border-line px-2 py-1 disabled:opacity-40"
          disabled={!preview || running || busy}>Start preview</button>
        <button type="button" className="rounded border border-line px-2 py-1 disabled:opacity-40"
          disabled={(!running && preview?.status !== 'failed') || busy} onClick={() => void changePreview(true)}>Stop preview</button>
        <span aria-live="polite" className="capitalize text-muted">{preview?.status ?? 'Checking status'}</span>
        {preview?.url && <a href={websiteEntry ? `${preview.url}?entry=${encodeURIComponent(websiteEntry)}` : preview.url}
          target="_blank" rel="noopener noreferrer" className="text-accent underline">
          Open preview
        </a>}
      </div>
      <p className="mt-2 text-muted">Previews serve a saved workspace snapshot. Stop and start again to pick up changes.</p>
      {(error || statusError || preview?.error) && <p role="alert" className="mt-1 text-red-400">
        {error || statusError || preview?.error}
      </p>}
    </form>
  )
}
