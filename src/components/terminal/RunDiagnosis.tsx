import { useEffect, useState } from 'react'
import { diagnoseTerminalExecution } from '../../lib/api.ts'
import { useAppStore } from '../../store/useAppStore.ts'
import { MarkdownContent } from '../chat/MarkdownContent.tsx'

export function RunDiagnosis({ project, executionId, automatic }: {
  project: string
  executionId: string
  automatic: boolean
}) {
  const [attempt, setAttempt] = useState(automatic ? 1 : 0)
  const [result, setResult] = useState<{ attempt: number; text?: string; error?: string }>()
  useEffect(() => {
    if (!attempt) return
    const controller = new AbortController()
    const { modelId } = useAppStore.getState()
    diagnoseTerminalExecution(project, executionId, modelId, controller.signal).then(({ diagnosis }) => {
      if (!controller.signal.aborted) setResult({ attempt, text: diagnosis })
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setResult({ attempt, error: error instanceof Error ? error.message : 'Diagnosis unavailable.' })
      }
    })
    return () => controller.abort()
  }, [attempt, executionId, project])

  if (!attempt || result?.error && result.attempt === attempt) return <>
    {result?.error && <p role="alert" className="text-muted">{result.error}</p>}
    <button type="button" onClick={() => setAttempt(current => current + 1)}>
      {attempt ? 'Retry diagnosis' : 'Ask Navik for a fix'}
    </button>
  </>
  if (result?.attempt !== attempt) return <p role="status" className="text-muted">Navik is diagnosing the failure…</p>
  return <div className="mt-2 font-sans">
    <h3 className="mb-1 font-semibold">Navik suggested fix</h3>
    <MarkdownContent content={result.text ?? ''} />
  </div>
}
