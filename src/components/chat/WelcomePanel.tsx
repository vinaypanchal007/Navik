import { NavikLogo } from '../ui/NavikLogo.tsx'
import { SuggestedPrompts } from './SuggestedPrompts.tsx'

export function WelcomePanel() {
  return (
    <div className="mb-8">
      <NavikLogo variant="wordmark" size={40} />
      <h1 className="mt-4 text-[28px] font-medium tracking-tight text-ink">What are we building today?</h1>
      <p className="mt-2 max-w-xl text-sm leading-relaxed text-muted">
        Navik plans, edits, and reviews code with you. Describe a task to start a chat, or open the
        workspace to look through a sample project.
      </p>
      <div className="mt-6">
        <SuggestedPrompts />
      </div>
    </div>
  )
}
