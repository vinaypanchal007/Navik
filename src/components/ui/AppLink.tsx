import type { AnchorHTMLAttributes } from 'react'
import { navigate } from '../../lib/routing.ts'

export function AppLink({ href, onClick, ...props }: AnchorHTMLAttributes<HTMLAnchorElement> & {
  href: '/' | '/login' | '/register' | '/app'
}) {
  return <a {...props} href={href} onClick={event => {
    onClick?.(event)
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey
      || (props.target && props.target !== '_self')) return
    event.preventDefault()
    navigate(href)
  }} />
}
