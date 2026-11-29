import { Check, Circle, Clock3, Square, X } from 'lucide-react'
import { useAppStore } from '../../store/useAppStore.ts'
import { IconButton } from '../ui/IconButton.tsx'

interface ActivityPanelProps {
  compact: boolean
  onClose: () => void
}

export function ActivityPanel({ compact, onClose }: ActivityPanelProps) {
  const agentStatus = useAppStore((state) => state.agentStatus)
  const agentIteration = useAppStore((state) => state.agentIteration)
  const agentTasks = useAppStore((state) => state.agentTasks)
  const agentActivity = useAppStore((state) => state.agentActivity)
  const agentTokenUsage = useAppStore((state) => state.agentTokenUsage)
  const approvals = useAppStore((state) => state.pendingAgentApprovals)
  const activeProjectId = useAppStore((state) => state.activeProjectId)
  const view = useAppStore((state) => state.view)
  const pendingAgentApprovals = view === 'workspace'
    ? approvals.filter(approval => approval.projectId === activeProjectId)
    : approvals
  const processingApprovalIds = useAppStore((state) => state.processingApprovalIds)
  const approveAgentEdit = useAppStore((state) => state.approveAgentEdit)
  const rejectAgentEdit = useAppStore((state) => state.rejectAgentEdit)

  return (
    <aside
      className={
        compact
          ? 'fixed inset-y-0 right-0 z-40 flex w-[min(340px,calc(100vw-24px))] flex-col border-l border-line bg-sidebar shadow-2xl'
          : 'flex w-72 shrink-0 flex-col border-l border-line bg-sidebar'
      }
      aria-label="Agent activity"
    >
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-3">
        <h2 className="min-w-0 flex-1 truncate text-sm font-medium">Activity</h2>
        <IconButton label="Close activity panel" onClick={onClose}>
          <X className="size-4" />
        </IconButton>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-3">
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
                    <p className="text-xs text-muted">{approval.validation ? 'Validate ' : 'Edit '}{approval.path}</p>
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
                        {processing ? 'Processing…' : 'Approve'}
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
    </aside>
  )
}
