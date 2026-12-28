import { useState, type FormEvent, type ReactNode } from 'react'

import { useLive, type LiveContextValue } from '../state/live'
import { ErrorPanel, LoadingPanel } from './ui'

/** Operator sign-in panel shown in place of operator-only pages. */
export function AuthGate({ pageName }: { pageName?: string }) {
  const live = useLive()
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [showToken, setShowToken] = useState(false)

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    if (!value.trim()) {
      setError('Enter the operator admin token.')
      return
    }
    const result = await live.signIn(value)
    if (!result.ok) {
      setError(result.error ?? 'Sign-in failed.')
      return
    }
    setValue('')
  }

  return (
    <div className="auth-layout">
      <section className="auth-card" aria-labelledby="auth-title">
        <div className="eyebrow">Operator access</div>
        <h1 id="auth-title" className="auth-title">
          Sign in to {pageName ?? 'the operator console'}
        </h1>
        <p className="auth-lead">
          Live agents, tasks, trust, audit and oversight actions use the operator API. Enter the
          admin bearer token configured on the backend as <code>AGENTMESH_ADMIN_TOKEN</code>.
        </p>

        {live.authInvalid && (
          <div className="notice notice-danger" role="alert">
            <div className="notice-body">
              <div className="notice-title">The previous token was rejected</div>
              <div className="notice-text">
                The backend answered <code>401</code>. If the backend was restarted with a different
                token, sign in again with the current value.
              </div>
            </div>
          </div>
        )}

        <form className="auth-form" onSubmit={onSubmit} noValidate>
          <label className="field" htmlFor="operator-token">
            <span className="field-label">Operator admin token</span>
            <div className="token-input-row">
              <input
                id="operator-token"
                className="input mono"
                type={showToken ? 'text' : 'password'}
                name="operator-token"
                value={value}
                onChange={(event) => {
                  setValue(event.target.value)
                  if (error) setError(null)
                }}
                placeholder="Paste the AGENTMESH_ADMIN_TOKEN value"
                autoComplete="off"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? 'operator-token-error' : 'operator-token-hint'}
                disabled={live.signingIn}
              />
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setShowToken((current) => !current)}
                aria-pressed={showToken}
              >
                {showToken ? 'Hide' : 'Show'}
              </button>
            </div>
            <span id="operator-token-hint" className="field-hint">
              Kept only in this browser tab’s <code>sessionStorage</code> and sent as{' '}
              <code>Authorization: Bearer …</code>. It is never bundled, logged or placed in a URL.
              Closing the tab signs you out.
            </span>
            {error && (
              <span id="operator-token-error" className="field-error" role="alert">
                {error}
              </span>
            )}
          </label>

          <div className="auth-actions">
            <button type="submit" className="btn btn-primary" disabled={live.signingIn}>
              {live.signingIn ? 'Checking token…' : 'Sign in as operator'}
            </button>
            <a className="btn btn-ghost" href="#/evidence/demo">
              View static demo evidence instead
            </a>
          </div>
        </form>

        <div className="auth-footnote">
          <strong>Boundaries respected:</strong> this console only calls operator/public read and
          oversight endpoints over <code>/api/v1</code>. Signed agent endpoints are never called
          from the browser, and no agent private key or seed credential is requested, stored or
          displayed.
        </div>
      </section>

      <aside className="auth-side" aria-label="Current public system status">
        <div className="auth-side-card">
          <div className="eyebrow">Public status (no token required)</div>
          <dl className="kv-grid kv-single">
            <div className="kv-item">
              <dt>Backend health</dt>
              <dd>
                {live.backendReachable === null
                  ? 'Checking…'
                  : live.backendReachable
                    ? 'Reachable — GET /api/v1/health returned ok'
                    : 'Unreachable — start the FastAPI server and retry'}
              </dd>
            </div>
            <div className="kv-item">
              <dt>Emergency stop</dt>
              <dd>
                {live.status === null
                  ? live.statusError ?? 'Checking…'
                  : live.status.estop_active
                    ? `ACTIVE since ${live.status.estop_at ?? '—'} — ${live.status.estop_reason ?? 'no reason'}`
                    : 'Not active'}
              </dd>
            </div>
            <div className="kv-item">
              <dt>API proxy</dt>
              <dd>
                Same-origin <code>/api</code> → FastAPI (set <code>AGENTMESH_API_URL</code> before
                starting Vite to change the target).
              </dd>
            </div>
          </dl>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void live.refreshPublic()}
          >
            Re-check public status
          </button>
        </div>
        <div className="auth-side-card">
          <div className="eyebrow">Just want the recorded run?</div>
          <p className="muted-text">
            The static evidence pages render the last generated demo run and M6 attack report
            directly from <code>demo_output/</code> and <code>attack_output/</code> and need no
            operator token.
          </p>
          <div className="link-row">
            <a className="btn btn-secondary btn-sm" href="#/evidence/demo">
              Demo run evidence
            </a>
            <a className="btn btn-secondary btn-sm" href="#/evidence/attacks">
              Attack reports
            </a>
          </div>
        </div>
      </aside>
    </div>
  )
}

export interface OperatorContext {
  token: string
  live: LiveContextValue
}

/**
 * Renders operator-only content only after a valid operator session and the
 * core live datasets are available. Handles the sign-in, loading and
 * API-unreachable states uniformly.
 */
export function RequireOperator({
  pageName,
  children,
}: {
  pageName?: string
  children: (context: OperatorContext) => ReactNode
}) {
  const live = useLive()

  if (!live.effectiveToken) return <AuthGate pageName={pageName} />

  const hasCoreData = live.owners !== null && live.agents !== null && live.tasks !== null

  if (!hasCoreData) {
    if (live.liveError && !live.loading) {
      return (
        <ErrorPanel
          title="Cannot load live network data"
          error={live.liveError}
          onRetry={() => void live.refreshAll()}
          context="Make sure the FastAPI backend is running and reachable through the Vite /api proxy."
        />
      )
    }
    return <LoadingPanel label="Loading live network data…" />
  }

  return <>{children({ token: live.effectiveToken, live })}</>
}
