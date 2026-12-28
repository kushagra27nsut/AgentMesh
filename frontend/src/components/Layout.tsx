import type { ReactNode } from 'react'

import { describeError, formatClock, formatDateTime } from '../api/format'
import type { HashRoute } from '../hooks/useHashRoute'
import { useLive } from '../state/live'
import { Badge, Dot } from './ui'

interface NavItem {
  href: string
  label: string
  page: string
  sub?: string
  hint?: string
}

const LIVE_NAV: NavItem[] = [
  { href: '#/overview', page: 'overview', label: 'Network Overview', hint: 'Network health and e-stop status' },
  { href: '#/agents', page: 'agents', label: 'Agent Directory', hint: 'Profiles, presence, trust and eligibility' },
  { href: '#/tasks', page: 'tasks', label: 'Task Explorer', hint: 'Assignments, artifacts, rematches' },
  { href: '#/trust', page: 'trust', label: 'Trust & Reputation', hint: 'Outcomes vs. bounded reviews' },
  { href: '#/audit', page: 'audit', label: 'Audit Log', hint: 'Hash-chained events and verification' },
  { href: '#/oversight', page: 'oversight', label: 'Human Oversight', hint: 'E-stop, suspension, permissions, cancel' },
]

const EVIDENCE_NAV: NavItem[] = [
  { href: '#/evidence/demo', page: 'evidence', sub: 'demo', label: 'Demo Run', hint: 'Recorded three-agent verified brief' },
  { href: '#/evidence/attacks', page: 'evidence', sub: 'attacks', label: 'Attack Reports', hint: 'Recorded M6 red-team suites' },
]

function isActive(item: NavItem, route: HashRoute): boolean {
  if (item.page === 'evidence') {
    return route.segments[0] === 'evidence' && (route.segments[1] ?? 'demo') === (item.sub ?? 'demo')
  }
  const first = route.segments[0] ?? 'overview'
  return first === item.page
}

function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 64 64" role="img" aria-label="AgentMesh">
      <rect width="64" height="64" rx="14" fill="#0b1120" />
      <g fill="none" stroke="#5eead4" strokeWidth="3" strokeLinecap="round">
        <path d="M32 16 16 44h32L32 16Z" />
        <path d="M32 30 16 44M32 30l16 14M32 30V16" />
      </g>
      <g fill="#e7edf8">
        <circle cx="32" cy="16" r="5" />
        <circle cx="16" cy="44" r="5" />
        <circle cx="48" cy="44" r="5" />
      </g>
      <circle cx="32" cy="30" r="4" fill="#5eead4" />
    </svg>
  )
}

function SidebarNav({
  route,
  live,
}: {
  route: HashRoute
  live: ReturnType<typeof useLive>
}) {
  return (
    <nav className="sidebar-nav" aria-label="Primary">
      <div className="nav-group-label">Live network</div>
      <ul className="nav-list">
        {LIVE_NAV.map((item) => {
          const active = isActive(item, route)
          return (
            <li key={item.href}>
              <a
                href={item.href}
                className={`nav-link ${active ? 'nav-link-active' : ''} ${
                  item.page === 'oversight' ? 'nav-link-oversight' : ''
                }`.trim()}
                aria-current={active ? 'page' : undefined}
                title={item.hint}
              >
                <span className="nav-link-label">{item.label}</span>
                {item.page === 'oversight' && live.status?.estop_active && (
                  <span className="nav-alert-dot" aria-label="Emergency stop active" />
                )}
              </a>
            </li>
          )
        })}
      </ul>

      <div className="nav-group-label nav-group-label-evidence">
        Static evidence <span className="nav-group-note">recorded snapshots</span>
      </div>
      <ul className="nav-list">
        {EVIDENCE_NAV.map((item) => {
          const active = isActive(item, route)
          return (
            <li key={item.href}>
              <a
                href={item.href}
                className={`nav-link nav-link-evidence ${active ? 'nav-link-active' : ''}`.trim()}
                aria-current={active ? 'page' : undefined}
                title={item.hint}
              >
                <span className="nav-link-label">{item.label}</span>
              </a>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}

export function Layout({ route, children }: { route: HashRoute; children: ReactNode }) {
  const live = useLive()
  const isEvidence = route.segments[0] === 'evidence'
  const estopActive = live.status?.estop_active === true

  const refresh = () => {
    void live.refreshAll()
  }

  return (
    <div className="app-shell">
      <button
        type="button"
        className="skip-link"
        onClick={() => document.getElementById('main-content')?.focus()}
      >
        Skip to main content
      </button>

      <aside className="sidebar">
        <div className="sidebar-brand">
          <BrandMark />
          <div>
            <div className="brand-name">AgentMesh</div>
            <div className="brand-sub">Operator Console</div>
          </div>
        </div>

        <SidebarNav route={route} live={live} />

        <div className="sidebar-foot">
          {live.effectiveToken ? (
            <>
              <div className="session-line">
                <Dot tone="green" /> Operator session active
              </div>
              <p className="sidebar-note">
                Token held in this tab’s sessionStorage only. Closing the tab signs you out.
              </p>
              <button type="button" className="btn btn-ghost btn-sm btn-block" onClick={live.signOut}>
                Sign out
              </button>
            </>
          ) : (
            <>
              <div className="session-line">
                <Dot tone={live.authInvalid ? 'red' : 'neutral'} />{' '}
                {live.authInvalid ? 'Operator session rejected' : 'Not signed in'}
              </div>
              <p className="sidebar-note">
                Live operator pages ask for the admin token. Static evidence pages stay readable
                without one.
              </p>
              {live.authInvalid && (
                <button type="button" className="btn btn-ghost btn-sm btn-block" onClick={live.signOut}>
                  Clear rejected session
                </button>
              )}
            </>
          )}
          <p className="sidebar-note sidebar-note-fine">
            Live data is read from <code>/api/v1</code>. Static evidence is read-only and never
            touches the running mesh.
          </p>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="topbar-left">
            <span className="topbar-scope">
              {isEvidence ? 'Static evidence viewer' : 'Live operator console'}
            </span>
            {live.lastUpdated && live.effectiveToken && (
              <span className="topbar-updated" title={new Date(live.lastUpdated).toLocaleString()}>
                Live data refreshed {formatClock(new Date(live.lastUpdated).toISOString())}
              </span>
            )}
          </div>

          <div className="topbar-right">
            {live.status === null ? (
              <span className="estop-pill estop-pill-unknown" role="status">
                <Dot tone="neutral" /> E-stop: checking…
              </span>
            ) : live.status.estop_active ? (
              <a
                href="#/oversight"
                className="estop-pill estop-pill-active"
                role="status"
                title={`Emergency stop active since ${live.status.estop_at ?? '—'} — ${live.status.estop_reason ?? ''}`}
              >
                <Dot tone="red" /> EMERGENCY STOP ACTIVE
              </a>
            ) : (
              <a
                href="#/oversight"
                className="estop-pill estop-pill-ok"
                role="status"
                title="Emergency stop is not active. Open Human Oversight to manage it."
              >
                <Dot tone="green" /> E-stop off · running
              </a>
            )}

            {live.backendReachable === false ? (
              <Badge tone="red" title="GET /api/v1/health failed">
                API unreachable
              </Badge>
            ) : live.effectiveToken ? (
              <Badge tone="green" title="Operator polling active (every 5s while tab is visible)">
                Live polling
              </Badge>
            ) : (
              <Badge tone="neutral" title="Public status polled without a token">
                Public status only
              </Badge>
            )}

            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={refresh}
              disabled={live.refreshing}
            >
              {live.refreshing ? 'Refreshing…' : 'Refresh'}
            </button>
          </div>
        </header>

        {estopActive && live.status && (
          <div className="estop-banner" role="alert">
            <div className="estop-banner-main">
              <div className="estop-banner-title">EMERGENCY STOP ACTIVE</div>
              <div className="estop-banner-text">
                Activated {formatDateTime(live.status.estop_at)} · reason:{' '}
                <strong>“{live.status.estop_reason ?? 'no reason recorded'}”</strong>. Protected work
                mutations are refused with HTTP 423 and audited as <code>system.estop_blocked</code>.
                Reads, e-stop resume, task cancellation and agent suspension / permission revocation
                remain available.
              </div>
            </div>
            <a className="btn btn-danger btn-sm" href="#/oversight">
              Open Human Oversight
            </a>
          </div>
        )}

        {live.backendReachable === false && (
          <div className="shell-warning" role="alert">
            <strong>Cannot reach the AgentMesh API.</strong> {live.statusError ?? 'The backend did not answer.'}{' '}
            Start the FastAPI server (see README quick start), confirm the Vite <code>/api</code>{' '}
            proxy target, then press Refresh.
          </div>
        )}

        {live.effectiveToken && live.liveError !== null && (
          <div className="shell-warning" role="alert">
            <strong>Live refresh failed:</strong> {describeError(live.liveError).message} Showing the
            last successfully loaded data
            {live.lastUpdated ? ` from ${formatClock(new Date(live.lastUpdated).toISOString())}` : ''}.
            Retrying automatically every 5 seconds.{' '}
            <button type="button" className="link-button" onClick={refresh}>
              Retry now
            </button>
          </div>
        )}

        <main id="main-content" tabIndex={-1} className="content">
          <div className="content-inner">{children}</div>
          <footer className="app-footer">
            AgentMesh operator console · Live views read the FastAPI backend through the same-origin{' '}
            <code>/api</code> proxy. Demo and attack evidence is a static snapshot served read-only
            from <code>/evidence</code>; agent private keys and seed credentials are never served.
          </footer>
        </main>
      </div>
    </div>
  )
}
