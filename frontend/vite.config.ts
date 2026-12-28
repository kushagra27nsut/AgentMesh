import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'

/**
 * AgentMesh operator console Vite configuration.
 *
 * - `/api` is proxied to the FastAPI server (default http://127.0.0.1:8000)
 *   so the browser stays same-origin and the existing backend needs no CORS
 *   changes. Override with AGENTMESH_API_URL when the API runs elsewhere.
 * - `/evidence/*` exposes only an explicit read-only allowlist of generated
 *   demo/attack evidence files from ../demo_output and ../attack_output. The
 *   demo `seed.json` (synthetic private keys), SQLite databases, WAL/SHM files
 *   and server logs are never served. In dev the allowlist is read live from
 *   disk; `vite build` copies available files into dist/evidence and writes
 *   dist/evidence/manifest.json.
 */

const FRONTEND_DIR = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(FRONTEND_DIR, '..')
const API_TARGET = process.env.AGENTMESH_API_URL || 'http://127.0.0.1:8000'

const EVIDENCE_ROOTS: Record<EvidenceGroup, string> = {
  demo: path.join(REPO_ROOT, 'demo_output'),
  attacks: path.join(REPO_ROOT, 'attack_output'),
}

const EVIDENCE_ALLOWLIST = {
  demo: [
    'verified_brief.json',
    'task_final.json',
    'task_created.json',
    'artifacts.json',
    'reviews.json',
    'agents.json',
    'workers.json',
    'audit.json',
    'verified_brief.md',
  ],
  attacks: [
    'attacks_report.json',
    'attacks_report.md',
    'impersonation.json',
    'fake_reviews.json',
    'bad_work.json',
  ],
} as const

type EvidenceGroup = keyof typeof EVIDENCE_ALLOWLIST

interface EvidenceFileRecord {
  name: string
  available: boolean
  size_bytes: number | null
  modified_at: string | null
  url: string
}

interface EvidenceManifest {
  generated_at: string
  policy: string
  groups: Record<EvidenceGroup, { source: string; files: EvidenceFileRecord[] }>
}

function statEvidenceFile(group: EvidenceGroup, name: string): EvidenceFileRecord {
  const url = `/evidence/${group}/${name}`
  try {
    const stat = fs.statSync(path.join(EVIDENCE_ROOTS[group], name))
    if (!stat.isFile()) {
      return { name, available: false, size_bytes: null, modified_at: null, url }
    }
    return {
      name,
      available: true,
      size_bytes: stat.size,
      modified_at: stat.mtime.toISOString(),
      url,
    }
  } catch {
    return { name, available: false, size_bytes: null, modified_at: null, url }
  }
}

function buildEvidenceManifest(): EvidenceManifest {
  const groups = {} as EvidenceManifest['groups']
  for (const group of Object.keys(EVIDENCE_ALLOWLIST) as EvidenceGroup[]) {
    groups[group] = {
      source: `${group === 'demo' ? 'demo_output' : 'attack_output'}/`,
      files: EVIDENCE_ALLOWLIST[group].map((name) => statEvidenceFile(group, name)),
    }
  }
  return {
    generated_at: new Date().toISOString(),
    policy:
      'Read-only allowlist of generated demo/attack evidence. seed.json (synthetic private keys), SQLite databases, WAL/SHM files, sources and server logs are never served.',
    groups,
  }
}

function contentTypeFor(name: string): string {
  if (name.endsWith('.json')) return 'application/json; charset=utf-8'
  if (name.endsWith('.md')) return 'text/markdown; charset=utf-8'
  return 'text/plain; charset=utf-8'
}

/**
 * Read-only evidence middleware shared by `vite dev` (serves the source
 * evidence directories) and `vite preview` (serves the copied files under
 * dist/evidence). Anything outside the allowlist — seed.json, SQLite/WAL/SHM
 * files, sources.json, server.log, traversal attempts — gets a JSON 404 and
 * never falls through to the SPA history fallback.
 */
function evidenceMiddleware(options: { built: boolean; outDir: string }) {
  return (req: { url?: string; method?: string }, res: import('node:http').ServerResponse, next: () => void) => {
    const pathname = (req.url || '').split('?')[0]
    if (!pathname.startsWith('/evidence/')) {
      next()
      return
    }
    let relative: string
    try {
      relative = decodeURIComponent(pathname.slice('/evidence/'.length))
    } catch {
      relative = ''
    }
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('X-Content-Type-Options', 'nosniff')

    const notFound = () => {
      res.statusCode = 404
      res.setHeader('Content-Type', 'application/json; charset=utf-8')
      res.end(JSON.stringify({ error: 'evidence_not_available' }))
    }

    if (relative === 'manifest.json') {
      if (options.built) {
        try {
          const body = fs.readFileSync(path.join(options.outDir, 'evidence', 'manifest.json'))
          res.statusCode = 200
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.setHeader('Content-Length', String(body.length))
          res.end(req.method === 'HEAD' ? undefined : body)
        } catch {
          notFound()
        }
        return
      }
      res.statusCode = 200
      res.setHeader('Content-Type', 'application/json; charset=utf-8')
      res.end(JSON.stringify(buildEvidenceManifest()))
      return
    }

    const match = /^(demo|attacks)\/([A-Za-z0-9_.-]+)$/.exec(relative)
    if (
      match === null ||
      !(EVIDENCE_ALLOWLIST[match[1] as EvidenceGroup] as readonly string[]).includes(match[2])
    ) {
      notFound()
      return
    }
    const group = match[1] as EvidenceGroup
    const name = match[2]
    const filePath = options.built
      ? path.join(options.outDir, 'evidence', group, name)
      : path.join(EVIDENCE_ROOTS[group], name)
    let stat: fs.Stats
    try {
      stat = fs.statSync(filePath)
    } catch {
      notFound()
      return
    }
    if (!stat.isFile()) {
      notFound()
      return
    }
    res.statusCode = 200
    res.setHeader('Content-Type', contentTypeFor(name))
    res.setHeader('Content-Length', String(stat.size))
    if (req.method === 'HEAD') {
      res.end()
      return
    }
    fs.createReadStream(filePath).pipe(res)
  }
}

function evidencePlugin(): Plugin {
  let outDir = path.join(FRONTEND_DIR, 'dist')

  return {
    name: 'agentmesh-evidence',
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir)
    },
    configureServer(server) {
      server.middlewares.use(evidenceMiddleware({ built: false, outDir }))
    },
    configurePreviewServer(server) {
      server.middlewares.use(evidenceMiddleware({ built: true, outDir }))
    },
    writeBundle(options) {
      const targetDir = options.dir ? path.resolve(options.dir) : outDir
      const manifest = buildEvidenceManifest()
      for (const group of Object.keys(EVIDENCE_ALLOWLIST) as EvidenceGroup[]) {
        for (const record of manifest.groups[group].files) {
          if (!record.available) continue
          const source = path.join(EVIDENCE_ROOTS[group], record.name)
          const destination = path.join(targetDir, 'evidence', group, record.name)
          fs.mkdirSync(path.dirname(destination), { recursive: true })
          fs.copyFileSync(source, destination)
        }
      }
      const manifestPath = path.join(targetDir, 'evidence', 'manifest.json')
      fs.mkdirSync(path.dirname(manifestPath), { recursive: true })
      fs.writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, 'utf-8')
    },
  }
}

const proxy = {
  '/api': {
    target: API_TARGET,
    changeOrigin: false,
  },
}

export default defineConfig({
  plugins: [react(), evidencePlugin()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy,
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
    proxy,
  },
  build: {
    sourcemap: false,
  },
})
