import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FolderPlus, LoaderCircle, X } from 'lucide-react'
import { createPortal } from 'react-dom'
import { IconButton } from '../ui/IconButton.tsx'
import './createProjectDialog.css'

interface CreateProjectDialogProps {
  open: boolean
  onClose: () => void
  onCreate: (name: string, description: string) => Promise<boolean>
}

export function CreateProjectDialog({ open, onClose, onCreate }: CreateProjectDialogProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  const nameInput = useRef<HTMLInputElement>(null)
  const submitting = useRef(false)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [touched, setTouched] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  const trimmedName = name.trim()
  const validation = !trimmedName ? 'Enter a project name.'
    : Array.from(trimmedName).length > 100 ? 'Use 100 characters or fewer.' : ''

  useEffect(() => {
    const element = dialog.current
    if (open && element && !element.open) {
      element.showModal()
      nameInput.current?.focus()
    }
  }, [open])

  function close() {
    if (!submitting.current) dialog.current?.close()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting.current) return
    setTouched(true)
    if (validation) return
    submitting.current = true
    setPending(true)
    setError('')
    try {
      if (await onCreate(trimmedName, description.trim())) {
        dialog.current?.close()
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not create the project. Try again.')
    } finally {
      submitting.current = false
      setPending(false)
    }
  }

  const nameError = touched ? validation : ''
  return createPortal(
    <dialog ref={dialog} className="project-dialog" aria-labelledby="create-project-title"
      aria-describedby="create-project-subtitle"
      onCancel={event => { event.preventDefault(); close() }}
      onClose={() => {
        setName('')
        setDescription('')
        setTouched(false)
        setError('')
        onClose()
      }}>
      <header className="flex items-start gap-3">
        <span className="project-dialog-icon grid size-10 shrink-0 place-items-center rounded-lg" aria-hidden="true"><FolderPlus size={21} /></span>
        <div className="min-w-0 flex-1">
          <h2 id="create-project-title" className="text-base font-semibold">Create new project</h2>
          <p id="create-project-subtitle" className="project-dialog-muted mt-1 text-sm">Start building something new with Navik.</p>
        </div>
        <IconButton label="Close project creation" className="project-dialog-close size-7 disabled:opacity-50" disabled={pending} onClick={close}>
          <X size={16} />
        </IconButton>
      </header>
      <form onSubmit={submit} noValidate className="mt-5 space-y-4" aria-busy={pending}>
        <div>
          <label className="mb-1.5 block text-sm font-medium" htmlFor="new-project-name">Project name</label>
          <input id="new-project-name" ref={nameInput} className="project-dialog-field" value={name}
            placeholder="e.g. My_Project" required disabled={pending}
            aria-invalid={Boolean(nameError)} aria-describedby={nameError ? 'new-project-name-error' : undefined}
            onBlur={() => setTouched(true)} onChange={event => { setName(event.target.value); setTouched(true); setError('') }} />
          {nameError && <p id="new-project-name-error" className="project-dialog-error mt-1 text-xs">{nameError}</p>}
        </div>
        <div>
          <label className="mb-1.5 block text-sm font-medium" htmlFor="new-project-description">
            Description <span className="project-dialog-muted font-normal">(optional)</span>
          </label>
          <input id="new-project-description" className="project-dialog-field" value={description} maxLength={500}
            disabled={pending} onChange={event => { setDescription(event.target.value); setError('') }} />
        </div>
        {error && <p className="project-dialog-error break-words text-sm" role="alert">{error}</p>}
        <footer className="flex flex-wrap justify-end gap-2 pt-1">
          <button type="button" disabled={pending} onClick={close} className="project-dialog-cancel">Cancel</button>
          <button type="submit" disabled={pending || Boolean(validation)} className="project-dialog-create">
            {pending && <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />}
            {pending ? 'Creating…' : 'Create project'}
          </button>
        </footer>
      </form>
    </dialog>,
    document.body,
  )
}
