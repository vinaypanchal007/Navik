import { BookOpen, Braces, Bug, Component } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { useAppStore } from '../../store/useAppStore.ts'

const PROMPTS: Array<{ id: string; label: string; icon: LucideIcon }> = [
  { id: 'react', label: 'Build a React application', icon: Component },
  { id: 'python', label: 'Create a Python API', icon: Braces },
  { id: 'debug', label: 'Debug my project', icon: Bug },
  { id: 'explain', label: 'Explain my code', icon: BookOpen },
]

export function SuggestedPrompts() {
  const setDraft = useAppStore((state) => state.setDraft)

  return (
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
      {PROMPTS.map((prompt) => {
        const Icon = prompt.icon
        return (
          <button
            key={prompt.id}
            type="button"
            onClick={() => setDraft(prompt.label)}
            className="flex items-center gap-2 rounded-lg border border-line bg-panel px-3 py-2.5 text-left text-sm text-muted transition-colors hover:border-line-strong hover:bg-raised hover:text-ink"
          >
            <Icon className="size-4 shrink-0 text-faint" />
            <span>{prompt.label}</span>
          </button>
        )
      })}
    </div>
  )
}
