import { useRef } from 'react'
import { LoaderCircle, Paperclip, SendHorizontal, Square, X } from 'lucide-react'
import { useMediaQuery } from '../../hooks/useMediaQuery.ts'
import { cn } from '../../lib/cn.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import { ModelMenu } from './ModelMenu.tsx'

interface ChatComposerProps {
  variant?: 'hero' | 'dock'
}

export function ChatComposer({ variant = 'dock' }: ChatComposerProps) {
  const draft = useAppStore((state) => state.draft)
  const setDraft = useAppStore((state) => state.setDraft)
  const attachments = useAppStore((state) => state.attachments)
  const addAttachments = useAppStore((state) => state.addAttachments)
  const removeAttachment = useAppStore((state) => state.removeAttachment)
  const sendMessage = useAppStore((state) => state.sendMessage)
  const isSending = useAppStore((state) => state.isSending)
  const activeConversationId = useAppStore((state) => state.activeConversationId)
  const generationConversationId = useAppStore((state) => state.generationConversationId)
  const stopGeneration = useAppStore((state) => state.stopGeneration)
  const isLoading = useAppStore((state) => state.isLoading)
  const enterToSend = useAppStore((state) => state.enterToSend)
  const fileRef = useRef<HTMLInputElement>(null)
  const compact = useMediaQuery('(max-width: 1023px)')
  const canSend = draft.trim().length > 0 && !isSending && !isLoading

  const submit = async () => {
    if (!canSend) return
    await sendMessage()
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault()
        void submit()
      }}
      className="rounded-3xl border border-line-strong bg-panel shadow-sm transition-colors focus-within:border-accent"
    >
      {attachments.length > 0 ? (
        <ul className="flex flex-wrap gap-2 px-3 pt-3">
          {attachments.map((name) => (
            <li key={name} className="flex max-w-full items-center gap-1 rounded-md bg-raised px-2 py-1 text-xs text-muted">
              <span className="truncate">{name}</span>
              <button
                type="button"
                aria-label={`Remove ${name}`}
                onClick={() => removeAttachment(name)}
                className="text-faint hover:text-ink"
              >
                <X className="size-3.5" />
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      <label className="block">
        <span className="sr-only">Message Navik</span>
        <textarea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== 'Enter' || event.shiftKey) return
            if (enterToSend) {
              event.preventDefault()
              void submit()
              return
            }
            if (event.metaKey || event.ctrlKey) {
              event.preventDefault()
              void submit()
            }
          }}
          rows={variant === 'hero' ? 3 : 2}
          placeholder="Ask Navik anything"
          autoFocus={variant === 'hero' && !compact}
          className={cn(
            'w-full resize-none bg-transparent px-3 pt-3 text-sm text-ink outline-none placeholder:text-faint',
            variant === 'hero' ? 'min-h-24' : 'min-h-14',
          )}
        />
      </label>

      <div className="flex items-center gap-1 px-2 pb-2">
        <input
          ref={fileRef}
          type="file"
          multiple
          className="hidden"
          onChange={(event) => {
            const names = Array.from(event.target.files ?? []).map((file) => file.name)
            addAttachments(names)
            event.target.value = ''
          }}
        />
        <button
          type="button"
          onClick={() => fileRef.current?.click()}
          className="inline-flex size-8 items-center justify-center rounded-md text-muted transition-colors hover:bg-hover hover:text-ink"
          aria-label="Reference a filename (contents not uploaded)"
          title="Reference a filename only; paste contents or use workspace files"
        >
          <Paperclip className="size-4" />
        </button>
        <ModelMenu />
        <span className="ml-auto hidden text-[11px] text-faint sm:inline">
          {enterToSend ? 'Enter to send' : 'Ctrl+Enter to send'}
        </span>
        <button
          type={isSending && generationConversationId === activeConversationId ? 'button' : 'submit'}
          onClick={
            isSending && generationConversationId === activeConversationId
              ? stopGeneration
              : undefined
          }
          disabled={
            isSending && generationConversationId === activeConversationId ? false : !canSend
          }
          className="inline-flex size-8 items-center justify-center rounded-full bg-accent-strong text-white transition-opacity enabled:hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
          aria-label={
            isSending && generationConversationId === activeConversationId
              ? 'Stop generation'
              : isSending
                ? 'Generating response'
                : 'Send message'
          }
          title={
            isSending && generationConversationId === activeConversationId
              ? 'Stop generation'
              : undefined
          }
        >
          {isSending && generationConversationId === activeConversationId ? (
            <Square className="size-3.5 fill-current" />
          ) : isSending ? (
            <LoaderCircle className="size-4 animate-spin" />
          ) : (
            <SendHorizontal className="size-4" />
          )}
        </button>
      </div>
    </form>
  )
}
