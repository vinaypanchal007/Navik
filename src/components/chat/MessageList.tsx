import { NavikLogo } from '../ui/NavikLogo.tsx'
import { useLayoutEffect, useRef } from 'react'
import { useActiveConversation } from '../../hooks/useActiveConversation.ts'
import { formatWhen } from '../../lib/format.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import type { ChatMessage } from '../../types/index.ts'
import { MarkdownContent } from './MarkdownContent.tsx'

const EMPTY_MESSAGES: ChatMessage[] = []

export function MessageList() {
  const conversation = useActiveConversation()
  const messages = conversation?.messages ?? EMPTY_MESSAGES
  const pending = useAppStore(state => {
    const message = state.pendingMessage
    return message && message.conversationId === state.activeConversationId
      && (message.projectId ?? '') === state.activeProjectId ? message : null
  })
  const viewportRef = useRef<HTMLDivElement>(null)
  const previousScrollHeight = useRef<number | null>(null)
  const loadOlderMessages = useAppStore((state) => state.loadOlderMessages)
  const isLoadingOlder = useAppStore((state) => state.isLoadingOlder)
  const retryMessage = useAppStore((state) => state.retryMessage)
  const selectFile = useAppStore((state) => state.selectFile)
  const hasOlderMessages = Boolean(
    conversation && conversation.messagesLoaded < conversation.messagesTotal,
  )

  useLayoutEffect(() => {
    const viewport = viewportRef.current
    if (!viewport) return
    if (previousScrollHeight.current !== null) {
      viewport.scrollTop += viewport.scrollHeight - previousScrollHeight.current
      previousScrollHeight.current = null
    } else {
      viewport.scrollTop = viewport.scrollHeight
    }
  }, [messages, pending])

  return (
    <div ref={viewportRef} className="min-h-0 min-w-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-3 py-4">
        {hasOlderMessages ? (
          <button
            type="button"
            disabled={isLoadingOlder}
            onClick={() => {
              previousScrollHeight.current = viewportRef.current?.scrollHeight ?? null
              void loadOlderMessages()
            }}
            className="self-center rounded-md border border-line px-3 py-1.5 text-xs text-muted hover:bg-hover disabled:opacity-50"
          >
            {isLoadingOlder ? 'Loading older messages…' : 'Load older messages'}
          </button>
        ) : null}
        {messages.map((message) => (
          <article key={message.id} className={`animate-rise flex min-w-0 gap-2 ${message.role === 'user' ? 'rounded-lg bg-panel px-3 py-2.5' : ''}`}>
            {message.role === 'assistant' && <NavikLogo size={22} className="mt-0.5" label="" />}
            <div className="min-w-0 flex-1">
              <div className="sr-only">
                {message.role === 'assistant' ? 'Navik' : 'You'}{' '}
                <time dateTime={message.createdAt}>{formatWhen(message.createdAt)}</time>
              </div>
              {message.content ? <MarkdownContent content={message.content} muted={message.role === 'assistant'} /> : null}
              {Boolean(message.citations?.length) && (
                <ul aria-label="Code sources" className="mt-2 space-y-1 text-xs">
                  {message.citations?.map((source) => (
                    <li key={source.source_id}>
                      <a
                        href="#workspace-source"
                        className="break-all text-accent underline underline-offset-2"
                        onClick={(event) => {
                          event.preventDefault()
                          void selectFile(source.path, source)
                        }}
                      >
                        {source.path}:{source.start_line}{source.end_line === source.start_line ? '' : `–${source.end_line}`}
                      </a>
                    </li>
                  ))}
                </ul>
              )}
              {message.status === 'streaming' ? (
                <p className="mt-2 flex items-center gap-2 text-xs text-faint" aria-live="polite">
                  <span className="size-1.5 animate-pulse rounded-full bg-accent" />
                  Navik is generating…
                </p>
              ) : null}
              {message.status === 'incomplete' ? (
                <div className="mt-2 flex items-center justify-between gap-3 text-xs text-rose-200">
                  <span>Response interrupted and not saved as complete.</span>
                  {message.requestId && conversation ? (
                    <button
                      type="button"
                      onClick={() => void retryMessage(conversation.id, message.requestId ?? '')}
                      className="rounded px-2 py-1 text-accent hover:bg-hover"
                    >
                      Retry
                    </button>
                  ) : null}
                </div>
              ) : null}
              {message.attachments.length > 0 ? (
                <ul className="mt-2 flex flex-wrap gap-2">
                  {message.attachments.map((name) => (
                    <li key={name} className="rounded-md bg-raised px-2 py-1 text-xs text-muted">
                      {name}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          </article>
        ))}
        {pending && (
          <article className="min-w-0 rounded-lg bg-panel px-3 py-2.5">
            <MarkdownContent content={pending.content} />
            {pending.attachments.map(name => <span key={name} className="mr-2 text-xs text-muted">{name}</span>)}
            <p role="status" className="mt-2 text-xs text-faint">Sending…</p>
          </article>
        )}
      </div>
    </div>
  )
}
