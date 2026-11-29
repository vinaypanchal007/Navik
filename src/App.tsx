import { lazy, Suspense, useEffect } from 'react'
import { NavikLogo } from './components/ui/NavikLogo.tsx'
import { LandingPage } from './pages/LandingPage.tsx'
import { navigate, routeRedirect, usePathname } from './lib/routing.ts'
import { useAuthStore } from './store/useAuthStore.ts'

const HomePage = lazy(() => import('./pages/HomePage.tsx').then(module => ({ default: module.HomePage })))
const AuthPage = lazy(() => import('./pages/AuthPage.tsx').then(module => ({ default: module.AuthPage })))

function LoadingNavik() {
  return <main className="grid min-h-screen place-items-center bg-canvas" aria-busy="true">
    <NavikLogo variant="wordmark" size={48} label="Loading Navik" />
  </main>
}

export default function App() {
  const pathname = usePathname().replace(/\/+$/, '') || '/'
  const status = useAuthStore(state => state.status)
  const initialize = useAuthStore(state => state.initialize)
  const isAuthPage = pathname === '/login' || pathname === '/register'
  const redirect = routeRedirect(pathname, status)

  useEffect(() => { void initialize() }, [initialize])
  useEffect(() => { if (redirect) navigate(redirect, true) }, [redirect])
  useEffect(() => {
    document.title = pathname === '/login' ? 'Log in — Navik' : pathname === '/register' ? 'Sign up — Navik'
      : pathname === '/app' ? 'Navik Workspace' : 'Navik | Navigate. Build. Create.'
  }, [pathname])

  if (pathname === '/') return <LandingPage status={status} />
  if (redirect || status === 'checking') return <LoadingNavik />
  return <Suspense fallback={<LoadingNavik />}>
    {isAuthPage ? <AuthPage key={pathname} mode={pathname === '/login' ? 'login' : 'register'} />
      : status === 'authenticated' && <HomePage />}
  </Suspense>
}
