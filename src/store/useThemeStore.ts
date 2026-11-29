import { create } from 'zustand'

type Theme = 'dark' | 'light'
const initialTheme = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'

export const useThemeStore = create<{ theme: Theme; toggleTheme: () => void }>((set) => ({
  theme: initialTheme,
  toggleTheme: () => set(state => {
    const theme = state.theme === 'dark' ? 'light' : 'dark'
    document.documentElement.dataset.theme = theme
    try { localStorage.setItem('navik-theme', theme) } catch { /* The choice still applies to this tab. */ }
    return { theme }
  }),
}))
