import icon from '../../assets/navik-icon.svg'
import logo from '../../assets/navik-logo.svg'
import darkLogo from '../../assets/navik-logo-dark.svg'
import lightLogo from '../../assets/navik-logo-light.svg'
import { useThemeStore } from '../../store/useThemeStore.ts'
import { cn } from '../../lib/cn.ts'

interface NavikLogoProps {
  variant?: 'icon' | 'wordmark'
  theme?: 'dark' | 'light' | 'system'
  size?: number
  className?: string
  label?: string
}

const adaptiveIcon = `${import.meta.env.BASE_URL}navik-favicon.svg`
const wordmarks = { dark: darkLogo, light: lightLogo, system: logo }

export function NavikLogo({
  variant = 'icon',
  theme: requestedTheme,
  size = 20,
  className,
  label = 'Navik',
}: NavikLogoProps) {
  const activeTheme = useThemeStore(state => state.theme)
  const theme = requestedTheme ?? activeTheme
  const square = variant === 'icon'
  const source = square ? (theme === 'system' ? adaptiveIcon : icon) : wordmarks[theme]

  if (square && theme === 'light') {
    return (
      <svg
        viewBox="0 0 120 120"
        width={size}
        height={size}
        role={label ? 'img' : undefined}
        aria-label={label || undefined}
        aria-hidden={!label}
        className={cn('block shrink-0', className)}
      >
        <path d="M14 61 L43 30 L43 88 L14 61Z" fill="#6366F1" />
        <path d="M106 59 L77 90 L77 32 L106 59Z" fill="#A5B4FC" />
        <path d="M43 30 L77 66 L77 90 L43 54Z" fill="#18181B" />
      </svg>
    )
  }

  return (
    <img
      src={source}
      alt={label}
      width={square ? size : (size * 284) / 120}
      height={size}
      className={cn('block shrink-0', className)}
    />
  )
}
