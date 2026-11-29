import { create } from 'zustand'
import {
  fetchCurrentUser,
  login as apiLogin,
  logout as apiLogout,
  register as apiRegister,
  type AuthUser,
} from '../lib/api.ts'

let initializationPromise: Promise<void> | null = null

interface AuthState {
  user: AuthUser | null
  status: 'checking' | 'authenticated' | 'unauthenticated'
  initializing: boolean
  error: string | null
  initialize: () => Promise<void>
  login: (email: string, password: string) => Promise<void>
  register: (fullName: string, email: string, password: string, confirmPassword: string) => Promise<void>
  logout: () => Promise<void>
  clearError: () => void
}

export const useAuthStore = create<AuthState>((set) => ({
  user: null,
  status: 'checking',
  initializing: true,
  error: null,
  initialize: async () => {
    if (initializationPromise) return initializationPromise
    initializationPromise = (async () => {
      set({ initializing: true, status: 'checking', error: null })
      try {
        const user = await fetchCurrentUser()
        set({ user, status: 'authenticated', initializing: false })
      } catch {
        set({ user: null, status: 'unauthenticated', initializing: false })
      } finally {
        initializationPromise = null
      }
    })()
    return initializationPromise
  },
  login: async (email, password) => {
    set({ error: null })
    try {
      const user = await apiLogin({ email, password })
      set({ user, status: 'authenticated', initializing: false })
    } catch (error) {
      set({ error: error instanceof Error ? error.message : 'Login failed.' })
      throw error
    }
  },
  register: async (fullName, email, password, confirmPassword) => {
    set({ error: null })
    try {
      const user = await apiRegister({ fullName, email, password, confirmPassword })
      set({ user, status: 'authenticated', initializing: false })
    } catch (error) {
      set({ error: error instanceof Error ? error.message : 'Registration failed.' })
      throw error
    }
  },
  logout: async () => {
    try {
      await apiLogout()
    } finally {
      set({ user: null, status: 'unauthenticated', initializing: false, error: null })
    }
  },
  clearError: () => set({ error: null }),
}))
