import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown } from 'lucide-react'
import { cn } from '../../lib/cn.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import type { ModelId } from '../../types/index.ts'

export function ModelMenu() {
  const modelId = useAppStore((state) => state.modelId)
  const setModelId = useAppStore((state) => state.setModelId)
  const models = useAppStore((state) => state.models)
  const modelLoadError = useAppStore((state) => state.modelLoadError)
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const current = models.find((model) => model.id === modelId) ?? models[0]

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const choose = (id: ModelId) => {
    setModelId(id)
    setOpen(false)
  }

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className="flex h-8 max-w-[180px] items-center gap-1 rounded-md px-2 text-xs text-muted transition-colors hover:bg-hover hover:text-ink"
      >
        <span className="truncate">{current?.label ?? 'No models available'}</span>
        <ChevronDown className="size-3.5 shrink-0" />
      </button>
      {open ? (
        <div
          role="listbox"
          aria-label="Model"
          className="animate-rise absolute bottom-full left-0 z-20 mb-2 w-64 rounded-lg border border-line bg-panel p-1 shadow-xl"
        >
          {models.map((model) => {
            const selected = model.id === modelId
            return (
              <button
                key={model.id}
                type="button"
                role="option"
                aria-selected={selected}
                onClick={() => choose(model.id)}
                className={cn(
                  'flex w-full items-start gap-2 rounded-md px-2 py-2 text-left hover:bg-hover',
                  selected && 'bg-hover',
                )}
              >
                <span className="min-w-0 flex-1">
                  <span className="block text-sm text-ink">{model.label}</span>
                  <span className="block text-xs text-faint">{model.detail}</span>
                </span>
                {selected ? <Check className="mt-0.5 size-4 text-accent" /> : null}
              </button>
            )
          })}
          {models.length === 0 ? (
            <p className="px-2 py-1.5 text-[11px] text-rose-200">
              {modelLoadError ?? 'No chat-capable models are available.'}
            </p>
          ) : null}
          <p className="px-2 py-1.5 text-[11px] text-faint">Models are discovered from the configured Groq account.</p>
        </div>
      ) : null}
    </div>
  )
}
