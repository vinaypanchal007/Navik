import { useEffect, useRef, useState } from 'react'
import { Check, Circle, Clock3, Sparkles, Square, X } from 'lucide-react'
import { useAppStore } from '../../store/useAppStore.ts'
import { useActiveConversation } from '../../hooks/useActiveConversation.ts'
import { ChatView } from '../chat/ChatView.tsx'
import { IconButton } from '../ui/IconButton.tsx'

interface ActivityPanelProps {
  compact: boolean
  onClose: () => void
  width: number
  onWidthChange: (width: number) => void
}

const MIN_WIDTH = 280
const MAX_WIDTH = 640

export function ActivityPanel({ compact, onClose, width, onWidthChange }: ActivityPanelProps) {
  const agentStatus = useAppStore((state) => state.agentStatus)
  const agentIteration = useAppStore((state) => state.agentIteration)
  const agentTasks = useAppStore((state) => state.agentTasks)
  const agentActivity = useAppStore((state) => state.agentActivity)
  const agentTokenUsage = useAppStore((state) => state.agentTokenUsage)
  const approvals = useAppStore((state) => state.pendingAgentApprovals)
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const conversation = useActiveConversation()
  const expiredValidation = useAppStore(state => state.expiredValidation?.conversationId === state.activeConversationId
    ? state.expiredValidation : null)
  const retryMessage = useAppStore(state => state.retryMessage)
  const isSending = useAppStore(state => state.isSending)
  const error = useAppStore(state => state.error)
  const clearError = useAppStore(state => state.clearError)
  const pendingAgentApprovals = approvals.filter(approval => approval.projectId === activeProjectId)
  const processingApprovalIds = useAppStore((state) => state.processingApprovalIds)
  const approveAgentEdit = useAppStore((state) => state.approveAgentEdit)
  const rejectAgentEdit = useAppStore((state) => state.rejectAgentEdit)
  const resizable = !compact
  const panel = useRef<HTMLElement>(null)
  const drag = useRef<{ pointerId: number; x: number; width: number }>(undefined)
  const [maximumWidth, setMaximumWidth] = useState(MAX_WIDTH)
  const visibleWidth = Math.min(width, maximumWidth)

  useEffect(() => {
    const container = panel.current?.parentElement
    if (!resizable || !container) return
    const measure = () => setMaximumWidth(Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, Math.floor(container.clientWidth * 0.55))))
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(container)
    return () => observer.disconnect()
  }, [resizable])

  function resize(nextWidth: number) {
    onWidthChange(Math.max(MIN_WIDTH, Math.min(nextWidth, maximumWidth)))
  }

  return (
    <aside
      ref={panel}
      className={
        compact
          ? 'fixed inset-y-0 right-0 z-40 flex w-[min(380px,calc(100vw-24px))] flex-col border-l border-line bg-raised shadow-2xl'
          : 'relative flex w-72 shrink-0 flex-col border-l border-line bg-raised'
      }
      style={resizable ? { width: visibleWidth } : undefined}
      aria-label="Activity"
    >
      {resizable && (
        <div role="separator" tabIndex={0} aria-label="Activity panel width" aria-orientation="vertical"
          aria-valuemin={MIN_WIDTH} aria-valuemax={maximumWidth} aria-valuenow={visibleWidth}
          className="absolute inset-y-0 -left-1 z-20 w-2 cursor-col-resize touch-none select-none hover:bg-accent/50 focus-visible:bg-accent/50"
          onPointerDown={(event) => {
            if (event.button !== 0) return
            event.currentTarget.focus()
            event.currentTarget.setPointerCapture(event.pointerId)
            drag.current = { pointerId: event.pointerId, x: event.clientX, width: visibleWidth }
          }}
          onPointerMove={(event) => {
            const start = drag.current
            if (start?.pointerId === event.pointerId) resize(start.width + start.x - event.clientX)
          }}
          onLostPointerCapture={() => { drag.current = undefined }}
          onKeyDown={(event) => {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
            event.preventDefault()
            resize(visibleWidth + (event.key === 'ArrowLeft' ? 16 : -16))
          }}
        />
      )}
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-3">
        <Sparkles className="size-3.5 shrink-0 text-accent" aria-hidden="true" />
        <h2 className="min-w-0 flex-1 truncate text-xs font-semibold tracking-wider text-muted uppercase">Activity</h2>
        <IconButton label="Close activity panel" onClick={onClose}>
          <X className="size-4" />
        </IconButton>
      </div>
      {error && (
        <div className="flex items-center gap-2 border-b border-line px-3 py-2 text-xs text-rose-200">
          <p role="alert" className="min-w-0 flex-1 break-words">{error}</p>
          <IconButton label="Dismiss error" onClick={clearError}><X className="size-4" /></IconButton>
        </div>
      )}

      <details open={pendingAgentApprovals.length > 0}
        className="flex max-h-[45%] shrink-0 flex-col overflow-y-auto border-b border-line">
          <summary className="cursor-pointer px-3 py-2 text-xs text-muted hover:text-ink">
            Agent run · {agentStatus}
            {pendingAgentApprovals.length > 0 && <span className="ml-2 text-accent">{pendingAgentApprovals.length} pending</span>}
          </summary>
        <div className="p-3">
            <section className="rounded-lg border border-line bg-panel p-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-medium text-muted">Agent run</h3>
                <span className="inline-flex items-center gap-1 rounded-full bg-raised px-2 py-1 text-[11px] text-muted">
                  {agentStatus === 'Running' ? <Clock3 className="size-3" /> : agentStatus === 'Cancelled' ? <Square className="size-3" /> : <Circle className="size-2 fill-current" />}
                  {agentStatus}
                </span>
              </div>
              <p className="mt-2 text-xs text-faint">Current iteration: {agentIteration}</p>
              <p className="mt-1 text-xs text-faint">
                Tokens: {agentTokenUsage.totalTokens.toLocaleString()} total · {agentTokenUsage.remainingTokens.toLocaleString()} remaining
              </p>
              <p className="mt-1 text-[10px] text-faint">
                {agentTokenUsage.requests} LLM request(s) · {agentTokenUsage.source} usage
              </p>
              {agentTasks.length > 0 ? (
                <ul className="mt-3 flex flex-col gap-1.5">
                  {agentTasks.map((task) => (
                    <li key={task.id} className="flex items-start gap-2 text-xs">
                      {task.status === 'Completed' ? <Check className="mt-0.5 size-3 text-accent-strong" /> : <Circle className="mt-1 size-2.5 text-faint" />}
                      <span className={task.status === 'Completed' ? 'text-muted' : 'text-faint'}>{task.title}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>
            {pendingAgentApprovals.length > 0 ? (
              <section className="mt-4 rounded-lg border border-accent/40 bg-panel p-3">
                <h3 className="text-xs font-medium text-muted">Approval required</h3>
                {pendingAgentApprovals.map((approval) => {
                  const processing = processingApprovalIds.includes(approval.approvalId)
                  return (
                    <div key={approval.approvalId} className="mt-3">
                    <p className="text-xs text-muted">{approval.validation ? 'Validate ' : approval.deletion ? 'Delete ' : 'Edit '}{approval.path}</p>
                    {approval.expiresAt && <p className="text-xs text-faint">Expires {new Date(approval.expiresAt).toLocaleTimeString()}</p>}
                    <pre className="mt-2 max-h-40 overflow-auto rounded bg-raised p-2 text-[10px] text-faint">{approval.diff}</pre>
                    <div className="mt-2 flex gap-2">
                      <button
                        type="button"
                        onClick={() => void approveAgentEdit(approval.approvalId)}
                        disabled={processing}
                        aria-busy={processing}
                        className="rounded bg-accent-strong px-2 py-1 text-[11px] text-white disabled:cursor-wait disabled:opacity-50"
                      >
                        {processing ? 'Processing…' : approval.deletion ? 'Delete' : 'Approve'}
                      </button>
                      <button
                        type="button"
                        onClick={() => void rejectAgentEdit(approval.approvalId)}
                        disabled={processing}
                        className="rounded border border-line px-2 py-1 text-[11px] text-muted disabled:cursor-wait disabled:opacity-50"
                      >
                        Reject
                      </button>
                    </div>
                    </div>
                  )
                })}
              </section>
            ) : null}
            <section className="mt-5">
              <h3 className="px-1 text-[11px] font-medium tracking-wide text-faint uppercase">Agent activity</h3>
              <ol className="mt-2 flex flex-col">
                {agentActivity.map((event) => (
                  <li key={event.id} className="relative flex gap-2.5 pb-4">
                    <span className="relative z-10 mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border border-line bg-sidebar text-faint">
                      <Check className="size-2.5" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="text-xs leading-relaxed text-muted">{event.label}</p>
                      <p className="mt-1 text-[10px] text-faint">{event.time}</p>
                    </div>
                  </li>
                ))}
              </ol>
            </section>

        </div>
      </details>
      <section aria-label="Workspace conversation" className="flex min-h-0 flex-1 flex-col pt-2">
        {conversation && <p className="truncate px-3 text-xs text-muted" title={conversation.title}>{conversation.title}</p>}
        {expiredValidation && (
          <div className="mx-3 mt-2 flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-panel px-2 py-1.5 text-xs">
            <p className="min-w-0 break-words text-muted" role="status">Run approval expired for {expiredValidation.path}.</p>
            <button type="button" disabled={isSending}
              className="rounded px-2 py-1 text-accent hover:bg-hover disabled:opacity-50"
              onClick={() => void retryMessage(expiredValidation.conversationId, expiredValidation.requestId)}>
              Request new approval
            </button>
          </div>
        )}
        <div className="min-h-0 flex-1"><ChatView /></div>
      </section>
    </aside>
  )
}
