import { NavikLogo } from '../ui/NavikLogo.tsx'
import { useEffect, useState } from 'react'
import { useAppStore } from '../../store/useAppStore.ts'
import { useMediaQuery } from '../../hooks/useMediaQuery.ts'
import { ActivityPanel } from '../activity/ActivityPanel.tsx'
import { Sidebar } from '../sidebar/Sidebar.tsx'
import { WorkspaceView } from '../workspace/WorkspaceView.tsx'
import { SettingsDialog } from './SettingsDialog.tsx'
import { TopBar } from './TopBar.tsx'

export function AppShell() {
  const activityOpen = useAppStore((state) => state.activityOpen)
  const mobileNavOpen = useAppStore((state) => state.mobileNavOpen)
  const setMobileNavOpen = useAppStore((state) => state.setMobileNavOpen)
  const toggleActivity = useAppStore((state) => state.toggleActivity)
  const initialized = useAppStore((state) => state.initialized)
  const isLoading = useAppStore((state) => state.isLoading)
  const error = useAppStore((state) => state.error)
  const initialize = useAppStore((state) => state.initialize)
  const retryInitialize = useAppStore((state) => state.retryInitialize)
  const clearError = useAppStore((state) => state.clearError)
  const compact = useMediaQuery('(max-width: 1023px)')
  const [activityWidth, setActivityWidth] = useState(380)

  useEffect(() => {
    void initialize()
  }, [initialize])

  return (
    <div className="flex h-full overflow-hidden bg-canvas font-sans text-ink">
      <Sidebar compact={compact} />
      {compact && mobileNavOpen ? (
        <button
          type="button"
          className="fixed inset-0 z-30 bg-black/50"
          aria-label="Close navigation"
          onClick={() => setMobileNavOpen(false)}
        />
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar compact={compact} />
        <div className="relative flex min-h-0 flex-1">
          <main className="min-w-0 flex-1">
            {!initialized ? (
              <div className="flex h-full items-center justify-center px-6">
                {error && !(compact && activityOpen) ? (
                  <div className="max-w-md rounded-lg border border-line bg-panel p-4 text-sm">
                    <p role="alert" className="flex items-center gap-2 text-rose-300"><NavikLogo label="" />{error}</p>
                    <button
                      type="button"
                      onClick={() => void retryInitialize()}
                      disabled={isLoading}
                      className="mt-3 rounded-md bg-raised px-3 py-1.5 text-xs text-ink hover:bg-hover disabled:opacity-50"
                    >
                      {isLoading ? 'Connecting…' : 'Retry connection'}
                    </button>
                  </div>
                ) : (
                  <p role="status" className="flex items-center gap-2 text-sm text-muted"><NavikLogo size={24} label="" />Loading saved workspace…</p>
                )}
              </div>
            ) : (
              <>
                {error && !(activityOpen) ? (
                  <div className="absolute top-2 right-3 left-3 z-20 flex items-center gap-3 rounded-md border border-rose-900/70 bg-panel px-3 py-2 text-xs text-rose-200 shadow-lg">
                    <NavikLogo label="" />
                    <p role="alert" className="min-w-0 flex-1">{error}</p>
                    <button
                      type="button"
                      onClick={clearError}
                      className="shrink-0 rounded px-2 py-1 text-muted hover:bg-hover hover:text-ink"
                    >
                      Dismiss
                    </button>
                  </div>
                ) : null}
                <WorkspaceView />
              </>
            )}
          </main>
          {activityOpen ? <ActivityPanel compact={compact} onClose={toggleActivity}
            width={activityWidth} onWidthChange={setActivityWidth} /> : null}
          {compact && activityOpen ? (
            <button
              type="button"
              className="fixed inset-0 z-30 bg-black/50 lg:hidden"
              aria-label="Close activity panel"
              onClick={toggleActivity}
            />
          ) : null}
        </div>
      </div>

      <SettingsDialog />
    </div>
  )
}
