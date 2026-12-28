import {
  useEffect,
  useId,
  useRef,
  type CSSProperties,
  type ReactNode,
} from 'react'

import { describeError, type Tone } from '../api/format'

// ---------------------------------------------------------------------------
// Badge / pills
// ---------------------------------------------------------------------------

export function Badge({
  tone = 'neutral',
  children,
  title,
  className = '',
}: {
  tone?: Tone
  children: ReactNode
  title?: string
  className?: string
}) {
  return (
    <span className={`badge badge-${tone} ${className}`.trim()} title={title}>
      {children}
    </span>
  )
}

export function Dot({ tone }: { tone: Tone }) {
  return <span className={`dot dot-${tone}`} aria-hidden="true" />
}

// ---------------------------------------------------------------------------
// Layout primitives
// ---------------------------------------------------------------------------

export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
}: {
  title: string
  description?: ReactNode
  actions?: ReactNode
  eyebrow?: string
}) {
  return (
    <header className="page-header">
      <div className="page-header-text">
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1>{title}</h1>
        {description && <p className="page-description">{description}</p>}
      </div>
      {actions && <div className="page-header-actions">{actions}</div>}
    </header>
  )
}

export function Card({
  title,
  subtitle,
  actions,
  children,
  className = '',
  tone,
  id,
}: {
  title?: ReactNode
  subtitle?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  tone?: 'danger' | 'success' | 'accent' | 'understudy' | 'static'
  id?: string
}) {
  return (
    <section id={id} className={`card ${tone ? `card-${tone}` : ''} ${className}`.trim()}>
      {(title || actions) && (
        <div className="card-head">
          <div className="card-head-text">
            {title && <h2 className="card-title">{title}</h2>}
            {subtitle && <p className="card-subtitle">{subtitle}</p>}
          </div>
          {actions && <div className="card-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  )
}

export function InlineNotice({
  tone = 'info',
  title,
  children,
  actions,
}: {
  tone?: 'info' | 'warn' | 'danger' | 'success' | 'static'
  title?: ReactNode
  children?: ReactNode
  actions?: ReactNode
}) {
  const role = tone === 'danger' ? 'alert' : undefined
  return (
    <div className={`notice notice-${tone}`} role={role}>
      <div className="notice-body">
        {title && <div className="notice-title">{title}</div>}
        {children && <div className="notice-text">{children}</div>}
      </div>
      {actions && <div className="notice-actions">{actions}</div>}
    </div>
  )
}

export function LoadingPanel({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="state-panel" role="status" aria-live="polite">
      <span className="state-mark" aria-hidden="true">
        ◌
      </span>
      <div>
        <div className="state-title">{label}</div>
        <div className="state-text">Waiting for the AgentMesh API to respond.</div>
      </div>
    </div>
  )
}

export function EmptyState({
  title,
  children,
}: {
  title: string
  children?: ReactNode
}) {
  return (
    <div className="empty-state">
      <div className="empty-title">{title}</div>
      {children && <div className="empty-text">{children}</div>}
    </div>
  )
}

export function ErrorPanel({
  error,
  title,
  onRetry,
  context,
}: {
  error: unknown
  title?: string
  onRetry?: () => void
  context?: ReactNode
}) {
  const description = describeError(error)
  return (
    <div className="state-panel state-panel-error" role="alert">
      <span className="state-mark" aria-hidden="true">
        !
      </span>
      <div className="state-content">
        <div className="state-title">
          {title ?? description.title}
          {description.code && <code className="code-chip">{description.code}</code>}
        </div>
        <div className="state-text">{description.message}</div>
        {description.items.length > 0 && (
          <ul className="state-list">
            {description.items.map((item, index) => (
              <li key={index}>{item}</li>
            ))}
          </ul>
        )}
        {context && <div className="state-text">{context}</div>}
        {onRetry && (
          <div className="state-actions">
            <button type="button" className="btn btn-secondary btn-sm" onClick={onRetry}>
              Retry
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Data display primitives
// ---------------------------------------------------------------------------

export interface KeyValueItem {
  label: ReactNode
  value: ReactNode
  mono?: boolean
  wide?: boolean
}

export function KeyValueList({ items }: { items: KeyValueItem[] }) {
  if (items.length === 0) return null
  return (
    <dl className="kv-grid">
      {items.map((item, index) => (
        <div key={index} className={`kv-item ${item.wide ? 'kv-wide' : ''}`.trim()}>
          <dt>{item.label}</dt>
          <dd className={item.mono ? 'mono' : undefined}>{item.value}</dd>
        </div>
      ))}
    </dl>
  )
}

export function JsonView({
  value,
  summary = 'Raw JSON',
  open = false,
  maxHeight,
}: {
  value: unknown
  summary?: string
  open?: boolean
  maxHeight?: number
}) {
  let text: string
  try {
    text = JSON.stringify(value, null, 2) ?? 'null'
  } catch {
    text = String(value)
  }
  const style: CSSProperties | undefined = maxHeight ? { maxHeight } : undefined
  return (
    <details className="json-view" open={open}>
      <summary>{summary}</summary>
      <pre className="json-pre" style={style}>
        {text}
      </pre>
    </details>
  )
}

export function Meter({
  value,
  tone = 'teal',
  label,
  marker,
}: {
  value: number
  tone?: Tone
  label: string
  /** Optional secondary marker position in [0, 1], e.g. outcome score. */
  marker?: number
}) {
  const clamped = Math.max(0, Math.min(1, value))
  const markerPct = marker === undefined ? null : Math.max(0, Math.min(1, marker)) * 100
  return (
    <div className="meter" role="img" aria-label={label}>
      <span className={`meter-fill meter-${tone}`} style={{ width: `${clamped * 100}%` }} />
      {markerPct !== null && (
        <span className="meter-marker" style={{ left: `${markerPct}%` }} aria-hidden="true" />
      )}
    </div>
  )
}

export function StaticEvidenceBanner({
  source,
  generatedAt,
  children,
}: {
  source: string
  generatedAt?: string | null
  children?: ReactNode
}) {
  return (
    <div className="static-banner" role="note">
      <div className="static-banner-head">
        <Badge tone="amber" className="badge-strong">
          Static evidence
        </Badge>
        <span className="static-banner-source">
          Recorded snapshot from <code>{source}</code>
          {generatedAt ? ` · generated ${generatedAt}` : ''}
        </span>
      </div>
      <p className="static-banner-text">
        {children ??
          'This page renders generated evidence files from disk. It is not a live API connection and nothing here changes the running mesh.'}
      </p>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Confirmation dialog
// ---------------------------------------------------------------------------

export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel,
  cancelLabel = 'Cancel',
  tone = 'primary',
  busy = false,
  confirmDisabled = false,
  onConfirm,
  onCancel,
}: {
  open: boolean
  title: string
  children: ReactNode
  confirmLabel: string
  cancelLabel?: string
  tone?: 'primary' | 'danger'
  busy?: boolean
  confirmDisabled?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    dialogRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onCancel()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, busy, onCancel])

  if (!open) return null

  return (
    <div
      className="dialog-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel()
      }}
    >
      <div
        ref={dialogRef}
        className="dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <h2 id={titleId} className="dialog-title">
          {title}
        </h2>
        <div className="dialog-body">{children}</div>
        <div className="dialog-actions">
          <button type="button" className="btn btn-secondary" onClick={onCancel} disabled={busy}>
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`btn ${tone === 'danger' ? 'btn-danger' : 'btn-primary'}`}
            onClick={onConfirm}
            disabled={busy || confirmDisabled}
          >
            {busy ? 'Working…' : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
