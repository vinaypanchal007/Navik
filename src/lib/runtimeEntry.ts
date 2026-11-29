import type { TerminalProfile } from './api.ts'

function filename(path: string) {
  return path.slice(path.lastIndexOf('/') + 1).toLowerCase()
}

function matchesMarker(profile: TerminalProfile, path: string) {
  const name = filename(path)
  return profile.markers.some(marker => marker.startsWith('*')
    ? name.endsWith(marker.slice(1).toLowerCase())
    : name === marker.toLowerCase())
}

function matchesExtension(profile: TerminalProfile, path: string) {
  return profile.extensions.some(extension => filename(path).endsWith(extension))
}

function nearestMarker(profile: TerminalProfile, path: string, paths: string[]) {
  return paths.filter(candidate => matchesMarker(profile, candidate)
    && path.startsWith(candidate.slice(0, candidate.lastIndexOf('/') + 1)))
    .sort((left, right) => right.lastIndexOf('/') - left.lastIndexOf('/'))[0]
}

export function detectedProfile(profiles: TerminalProfile[], path: string, paths: string[]) {
  const marker = profiles.find(profile => matchesMarker(profile, path))
  if (marker) return marker
  if (path.toLowerCase().endsWith('.java')) {
    const build = profiles.filter(profile => ['maven', 'gradle'].includes(profile.id))
      .map(profile => ({ profile, marker: nearestMarker(profile, path, paths) }))
      .filter(item => item.marker)
      .sort((left, right) => (right.marker?.lastIndexOf('/') ?? 0) - (left.marker?.lastIndexOf('/') ?? 0))[0]
    if (build) return build.profile
  }
  return profiles.find(profile => matchesExtension(profile, path))
}

export function runtimeEntry(profile: TerminalProfile, path: string, paths: string[]) {
  if (matchesMarker(profile, path)) return path
  if (matchesExtension(profile, path)) return nearestMarker(profile, path, paths) ?? path
  if (['maven', 'gradle'].includes(profile.id) && path.toLowerCase().endsWith('.java')) {
    return nearestMarker(profile, path, paths)
  }
}
