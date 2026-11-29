export function formatWhen(iso: string) {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''

  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  if (sameDay) {
    return date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  }

  return date.toLocaleDateString([], { month: 'short', day: 'numeric' })
}

export function titleFromContent(content: string, fallback: string) {
  const normalized = content.replace(/\s+/g, ' ').trim()
  if (!normalized) return fallback
  if (normalized.length <= 48) return normalized
  return `${normalized.slice(0, 48)}…`
}
