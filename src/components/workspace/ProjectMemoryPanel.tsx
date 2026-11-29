import { useEffect, useState } from 'react'
import {
  deleteProjectMemory, listProjectMemory, saveProjectMemory,
  type ProjectMemoryEntry,
} from '../../lib/api.ts'

function errorMessage(failure: unknown) {
  return failure instanceof Error ? failure.message : 'Project memory could not be updated.'
}

export function ProjectMemoryPanel({ projectId }: { projectId: string }) {
  const [entries, setEntries] = useState<ProjectMemoryEntry[] | null>(null)
  const [draft, setDraft] = useState('')
  const [editing, setEditing] = useState<string>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loadVersion, setLoadVersion] = useState(0)

  useEffect(() => {
    let active = true
    void listProjectMemory(projectId).then(
      result => { if (active) setEntries(result) },
      failure => { if (active) setError(errorMessage(failure)) },
    )
    return () => { active = false }
  }, [projectId, loadVersion])

  function clearDraft() {
    setDraft('')
    setEditing(undefined)
  }

  async function save() {
    if (busy || !draft.trim()) return
    setBusy(true)
    setError('')
    try {
      const saved = await saveProjectMemory(projectId, draft.trim(), editing)
      setEntries(current => [saved, ...(current ?? []).filter(entry => entry.id !== saved.id)])
      clearDraft()
    } catch (failure) {
      setError(errorMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function remove(entryId: string) {
    if (!window.confirm('Delete this project memory entry?')) return
    setBusy(true)
    setError('')
    try {
      await deleteProjectMemory(projectId, entryId)
      setEntries(current => current?.filter(entry => entry.id !== entryId) ?? [])
      if (editing === entryId) clearDraft()
    } catch (failure) {
      setError(errorMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="space-y-3 p-3 text-sm">
      <h2 className="font-medium">Project Memory</h2>
      <p className="text-xs text-muted">Saved decisions and preferences for chats in this project.</p>
      {error && <p role="alert" className="break-words text-xs text-rose-400">{error}</p>}
      {entries === null ? (
        error ? <button type="button" className="workspace-button" onClick={() => {
          setError('')
          setLoadVersion(value => value + 1)
        }}>Retry</button> : <p role="status" className="text-xs text-muted">Loading project memory…</p>
      ) : (
        <>
          <form className="space-y-2" onSubmit={event => {
            event.preventDefault()
            void save()
          }}>
            <label className="block text-xs text-muted">
              {editing ? 'Edit entry' : 'New memory entry'}
              <textarea className="mt-1 w-full rounded-md border border-line bg-canvas px-2 py-1.5 text-sm text-ink"
                value={draft} onChange={event => setDraft(event.target.value)}
                maxLength={500} rows={3} disabled={busy} />
            </label>
            <div className="flex flex-wrap gap-1">
              <button type="submit" className="workspace-button" disabled={busy || !draft.trim()}>
                {editing ? 'Save changes' : 'Add entry'}
              </button>
              {editing && <button type="button" className="workspace-button" disabled={busy} onClick={clearDraft}>Cancel</button>}
            </div>
          </form>
          {entries.length === 0 ? <p className="text-xs text-muted">No project memory yet.</p> : (
            <ul className="space-y-2">
              {entries.map(entry => (
                <li key={entry.id} className="space-y-1 rounded-md border border-line bg-panel p-2">
                  <p className="whitespace-pre-wrap break-words text-xs">{entry.text}</p>
                  <div className="flex gap-1">
                    <button type="button" className="workspace-button" disabled={busy} onClick={() => {
                      setEditing(entry.id)
                      setDraft(entry.text)
                      setError('')
                    }}>Edit</button>
                    <button type="button" className="workspace-button" disabled={busy}
                      onClick={() => void remove(entry.id)}>Delete</button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  )
}
