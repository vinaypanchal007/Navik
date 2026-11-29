import { NavikLogo } from '../components/ui/NavikLogo.tsx'
import { useEffect, useState } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { AppLink } from '../components/ui/AppLink.tsx'
import { useAuthStore } from '../store/useAuthStore.ts'

export function AuthPage({ mode }: { mode: 'login' | 'register' }) {
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState('')
  const { login, register, error, clearError } = useAuthStore()

  useEffect(() => { clearError() }, [clearError])

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (submitting) return
    setFormError('')
    if (mode === 'register' && password !== confirmPassword) {
      setFormError('Passwords do not match.')
      return
    }
    setSubmitting(true)
    try {
      if (mode === 'login') {
        await login(email, password)
      } else {
        await register(fullName, email, password, confirmPassword)
      }
    } catch {
      // The auth store exposes the user-facing error.
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-8 text-ink">
      <div className="w-full max-w-md rounded-2xl border border-line bg-panel p-6 shadow-2xl">
        <div className="mb-6">
          <div className="mb-4">
            <NavikLogo variant="wordmark" size={48} />
            <p className="text-sm text-muted">Navigate. Build. Create.</p>
          </div>
          <h1 className="text-2xl font-semibold">{mode === 'login' ? 'Sign in to Navik' : 'Create your Navik account'}</h1>
        </div>
        <form onSubmit={submit} className="space-y-4">
          {mode === 'register' && (
            <label className="block text-sm text-muted">
              Full name
              <input autoComplete="name" value={fullName} onChange={(event) => setFullName(event.target.value)} required
                className="mt-1 w-full rounded-lg border border-line bg-canvas px-3 py-2.5 outline-none focus:border-indigo-400" />
            </label>
          )}
          <label className="block text-sm text-muted">
            Email
            <input type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} required
              className="mt-1 w-full rounded-lg border border-line bg-canvas px-3 py-2.5 outline-none focus:border-indigo-400" />
          </label>
          <label className="block text-sm text-muted">
            Password
            <div className="relative mt-1">
              <input type={showPassword ? 'text' : 'password'} autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                value={password} onChange={(event) => setPassword(event.target.value)} required minLength={mode === 'register' ? 12 : 1} maxLength={128}
                className="w-full rounded-lg border border-line bg-canvas px-3 py-2.5 pr-10 outline-none focus:border-indigo-400" />
              <button type="button" aria-label={showPassword ? 'Hide password' : 'Show password'} onClick={() => setShowPassword((value) => !value)}
                className="absolute right-2 top-2.5 text-muted">
                {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
              </button>
            </div>
          </label>
          {mode === 'register' && (
            <>
              <label className="block text-sm text-muted">
                Confirm password
                <input type={showPassword ? 'text' : 'password'} autoComplete="new-password" value={confirmPassword}
                  onChange={(event) => setConfirmPassword(event.target.value)} required minLength={12} maxLength={128}
                  className="mt-1 w-full rounded-lg border border-line bg-canvas px-3 py-2.5 outline-none focus:border-indigo-400" />
              </label>
              <p className="text-xs text-muted">Use at least 12 characters, up to 128. Spaces are allowed.</p>
            </>
          )}
          {(formError || error) && <p role="alert" className="auth-error rounded-lg border border-red-500/25 bg-red-500/10 px-3 py-2 text-sm">{formError || error}</p>}
          <button type="submit" disabled={submitting} className="w-full rounded-lg bg-indigo-700 px-4 py-2.5 font-medium text-white hover:bg-indigo-800 disabled:opacity-60">
            {submitting ? 'Please wait...' : mode === 'login' ? 'Sign in' : 'Create account'}
          </button>
        </form>
        <p className="mt-5 text-center text-sm text-muted">
          {mode === 'login' ? <>Don't have an account? <AppLink href="/register" className="font-medium text-accent underline">Sign up</AppLink></>
            : <>Already have an account? <AppLink href="/login" className="font-medium text-accent underline">Log in</AppLink></>}
        </p>
        <AppLink href="/" className="mt-3 block text-center text-sm text-muted underline">Back to Navik homepage</AppLink>
      </div>
    </main>
  )
}
