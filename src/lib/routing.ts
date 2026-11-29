import { useSyncExternalStore } from 'react'

function subscribe(listener: () => void) {
  window.addEventListener('popstate', listener)
  return () => window.removeEventListener('popstate', listener)
}

export function usePathname() {
  return useSyncExternalStore(subscribe, () => window.location.pathname)
}

export function navigate(path: '/' | '/login' | '/register' | '/app', replace = false) {
  if (window.location.pathname === path && !window.location.search && !window.location.hash) return
  if (replace) window.history.replaceState(null, '', path)
  else window.history.pushState(null, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
  window.scrollTo(0, 0)
}

export function routeRedirect(pathname: string, status: 'checking' | 'authenticated' | 'unauthenticated') {
  if (pathname === '/') return null
  if (pathname === '/login' || pathname === '/register') return status === 'authenticated' ? '/app' : null
  if (pathname === '/app') return status === 'unauthenticated' ? '/login' : null
  return '/'
}
