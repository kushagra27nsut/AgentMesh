import { useEffect, useState } from 'react'

export interface HashRoute {
  /** Normalized path, e.g. "/tasks/<id>". */
  path: string
  segments: string[]
}

export function parseHash(hash: string): HashRoute {
  const withoutPrefix = hash.replace(/^#\/?/, '').split('?')[0].replace(/\/+$/, '')
  const segments = withoutPrefix
    ? withoutPrefix.split('/').map((segment) => {
        try {
          return decodeURIComponent(segment)
        } catch {
          return segment
        }
      })
    : []
  return { path: `/${segments.join('/')}`, segments }
}

/** Tiny dependency-free hash router (works in dev, preview and static hosting). */
export function useHashRoute(): HashRoute {
  const [route, setRoute] = useState<HashRoute>(() => parseHash(window.location.hash))

  useEffect(() => {
    const onChange = () => setRoute(parseHash(window.location.hash))
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  return route
}

export function navigate(path: string): void {
  const normalized = path.startsWith('/') ? path : `/${path}`
  const target = `#${normalized}`
  if (window.location.hash !== target) {
    window.location.hash = target
  }
}
