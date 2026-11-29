import { useEffect, useRef, useState, type FormEvent } from 'react'
import { createPortal } from 'react-dom'
import { LoaderCircle, Trash2, X } from 'lucide-react'
import { IconButton } from '../ui/IconButton.tsx'
import './createProjectDialog.css'

export function DeleteProjectDialog({ project, hasDrafts, onDelete, onClose }: {
  project: { id: string; name: string } | null
  hasDrafts: boolean
  onDelete: (id: string) => Promise<boolean>
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const submitting = useRef(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    const element = dialog.current
    if (project && element && !element.open) {
      element.showModal()
      cancel.current?.focus()
    }
  }, [project])

  function close() {
    if (!submitting.current) dialog.current?.close()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!project || submitting.current) return
    submitting.current = true
    setPending(true)
    setError('')
    try {
      if (await onDelete(project.id)) dialog.current?.close()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not delete the project. Try again.')
    } finally {
      submitting.current = false
      setPending(false)
    }
  }

  return createPortal(
    <dialog ref={dialog} className="project-dialog" role="alertdialog" aria-labelledby="delete-project-title"
      aria-describedby="delete-project-description"
      onCancel={event => { event.preventDefault(); close() }}
      onClose={() => { setError(''); onClose() }}>
      <header className="flex items-start gap-3">
        <span className="project-dialog-danger-icon grid size-10 shrink-0 place-items-center rounded-lg" aria-hidden="true"><Trash2 size={20} /></span>
        <div className="min-w-0 flex-1">
          <h2 id="delete-project-title" className="text-base font-semibold">Delete project?</h2>
          <p id="delete-project-description" className="project-dialog-muted mt-1 break-words text-sm">
            Delete <strong>{project?.name}</strong> from Navik? Linked conversations will be kept and unlinked.
            {hasDrafts && ' Unsaved edits in this project will be lost.'}
          </p>
        </div>
        <IconButton label="Close project deletion" className="project-dialog-close size-7" disabled={pending} onClick={close}>
          <X size={16} />
        </IconButton>
      </header>
      <form onSubmit={submit} className="mt-5 space-y-4" aria-busy={pending}>
        {error && <p className="project-dialog-error break-words text-sm" role="alert">{error}</p>}
        <footer className="flex flex-wrap justify-end gap-2">
          <button ref={cancel} type="button" disabled={pending} onClick={close} className="project-dialog-cancel">Cancel</button>
          <button type="submit" disabled={pending || !project} className="project-dialog-delete">
            {pending && <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />}
            {pending ? 'Deleting…' : 'Delete project'}
          </button>
        </footer>
      </form>
    </dialog>,
    document.body,
  )
}
