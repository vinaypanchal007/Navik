import type { ReactNode } from 'react'

interface NavSectionProps {
  title: string
  caption?: string
  action?: ReactNode
  children: ReactNode
}

export function NavSection({ title, caption, action, children }: NavSectionProps) {
  return (
    <section className="mt-5">
      <div className="flex items-start px-2">
        <div className="min-w-0 flex-1">
          <h2 className="text-[11px] font-medium tracking-wide text-faint uppercase">{title}</h2>
          {caption ? <p className="mt-0.5 text-[11px] text-faint">{caption}</p> : null}
        </div>
        {action}
      </div>
      <div className="mt-1.5 flex flex-col gap-0.5">{children}</div>
    </section>
  )
}
