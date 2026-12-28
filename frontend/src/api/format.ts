/** Display formatting and human-readable labels (no data fetching here). */

import { ApiError } from './client'
import type { ArtifactType, AssignmentRole, AssignmentStatus, TaskStatus } from './types'

export type Tone = 'neutral' | 'green' | 'red' | 'amber' | 'blue' | 'purple' | 'teal'

export function formatDateTime(iso: string | null | undefined, variant: 'full' | 'short' = 'full'): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  if (variant === 'short') {
    return date.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    })
  }
  return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' })
}

export function formatClock(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleTimeString(undefined, { hour12: false })
}

export function formatRelative(iso: string | null | undefined, nowMs: number = Date.now()): string {
  if (!iso) return 'never'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const diffSeconds = Math.floor((nowMs - date.getTime()) / 1000)
  if (diffSeconds < 5) return 'just now'
  if (diffSeconds < 60) return `${diffSeconds}s ago`
  if (diffSeconds < 3600) return `${Math.floor(diffSeconds / 60)}m ago`
  if (diffSeconds < 86400) return `${Math.floor(diffSeconds / 3600)}h ago`
  return `${Math.floor(diffSeconds / 86400)}d ago`
}

export function fixed(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toFixed(digits)
}

export function signed(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  const rendered = value.toFixed(digits)
  return value > 0 ? `+${rendered}` : rendered
}

export function pct(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(digits)}%`
}

export function shortId(id: string | null | undefined, length = 8): string {
  if (!id) return '—'
  return id.length <= length ? id : id.slice(0, length)
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

export function starRating(rating: number): string {
  const clamped = Math.max(0, Math.min(5, Math.round(rating)))
  return '★'.repeat(clamped) + '☆'.repeat(5 - clamped)
}

export function ratingToScore(rating: number): number {
  return (rating - 1) / 4
}

// ---------------------------------------------------------------------------
// Labels and tone maps
// ---------------------------------------------------------------------------

export function titleCase(value: string): string {
  return value
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

export const TASK_STATUS_LABEL: Record<TaskStatus, string> = {
  blocked: 'Blocked',
  open: 'Open',
  assigned: 'Assigned',
  in_progress: 'In progress',
  awaiting_acceptance: 'Awaiting acceptance',
  completed: 'Completed',
  cancelled: 'Cancelled',
}

export const TASK_STATUS_TONE: Record<TaskStatus, Tone> = {
  blocked: 'amber',
  open: 'blue',
  assigned: 'blue',
  in_progress: 'teal',
  awaiting_acceptance: 'purple',
  completed: 'green',
  cancelled: 'neutral',
}

export const ASSIGNMENT_STATUS_TONE: Record<AssignmentStatus, Tone> = {
  assigned: 'blue',
  in_progress: 'teal',
  completed: 'green',
  failed: 'red',
  cancelled: 'neutral',
}

export const ROLE_LABEL: Record<AssignmentRole, string> = {
  scout: 'Scout',
  scribe: 'Scribe',
  auditor: 'Auditor',
}

export const ROLE_DESCRIPTION: Record<AssignmentRole, string> = {
  scout: 'Research — gathers findings, exact quotations and source IDs',
  scribe: 'Synthesis — writes the brief with complete citation coverage',
  auditor: 'Verification — re-checks the synthesis against research and hashes',
}

export const ARTIFACT_TYPE_LABEL: Record<ArtifactType, string> = {
  research: 'Research artifact',
  synthesis: 'Synthesis artifact',
  verification: 'Verification artifact',
}

export const ACTIVE_TASK_STATUSES: readonly TaskStatus[] = [
  'blocked',
  'open',
  'assigned',
  'in_progress',
  'awaiting_acceptance',
]

export function isActiveTask(task: { status: TaskStatus }): boolean {
  return ACTIVE_TASK_STATUSES.includes(task.status)
}

/** Known audit actions (used to seed the audit filter); unknown actions still render. */
export const KNOWN_AUDIT_ACTIONS: readonly string[] = [
  'agent.registered',
  'agent.updated',
  'assignment.updated',
  'auth.failed',
  'auth.permission_denied',
  'owner.created',
  'review.created',
  'review.rejected',
  'submission.accepted',
  'submission.rejected',
  'system.estop_activated',
  'system.estop_blocked',
  'system.estop_cleared',
  'task.accepted',
  'task.assigned',
  'task.assignment_failed',
  'task.cancelled',
  'task.created',
  'task.rejected',
  'task.status_changed',
  'task.unblocked',
  'trust.updated',
]

export function auditActionTone(action: string): Tone {
  if (action.startsWith('system.estop_activated') || action.startsWith('system.estop_blocked')) return 'red'
  if (action.startsWith('system.estop_cleared')) return 'green'
  if (action.startsWith('auth.')) return 'amber'
  if (
    action === 'review.rejected' ||
    action === 'submission.rejected' ||
    action === 'task.rejected' ||
    action === 'task.assignment_failed'
  ) {
    return 'red'
  }
  if (action === 'trust.updated') return 'purple'
  if (action === 'review.created') return 'blue'
  if (
    action === 'submission.accepted' ||
    action === 'task.accepted' ||
    action === 'task.assigned'
  ) {
    return 'green'
  }
  if (action === 'task.cancelled' || action === 'task.status_changed') return 'amber'
  return 'neutral'
}

/**
 * Human-readable explanation for backend discovery exclusion reason codes
 * (see backend/app/discovery.py `_exclusion_reasons` and `tasks.py`), without
 * re-implementing or second-guessing the backend's eligibility decision.
 */
export function humanizeExclusionReason(code: string): string {
  const [kind, ...rest] = code.split(':')
  const detail = rest.join(':')
  switch (kind) {
    case 'missing_capability':
      return `Missing capability “${detail}”`
    case 'missing_permission':
      return `Missing permission “${detail}”`
    case 'trust_below_threshold': {
      const match = /^([0-9.]+)<([0-9.]+)$/.exec(detail)
      return match
        ? `Trust ${match[1]} is below the task minimum ${match[2]}`
        : `Trust below threshold (${detail})`
    }
    case 'agent_suspended':
      return 'Agent is suspended'
    case 'agent_offline':
      return 'Agent is offline (no recent heartbeat)'
    case 'agent_busy':
      return 'Busy with another active assignment'
    case 'agent_failed_on_task':
      return 'Previously failed on this task'
    case 'agent_already_assigned_to_task':
      return 'Already assigned to this task'
    default:
      return code
  }
}

/** Human-readable form of an assignment `status_reason` recorded by the backend. */
export function humanizeStatusReason(reason: string | null | undefined): string {
  if (!reason) return '—'
  if (reason.startsWith('validation_failed:')) {
    const parts = reason.split(':')
    const validator = parts[1] ?? 'validator'
    const errors = parts.slice(2).join(':')
    return `Rejected by deterministic validator ${validator}${errors ? ` — ${errors}` : ''}`
  }
  if (reason.startsWith('human_rejected:')) {
    return `Rejected by human reviewer${reason.slice('human_rejected:'.length) ? ` — ${reason.slice('human_rejected:'.length)}` : ''}`
  }
  if (reason === 'human_rejected') return 'Rejected by human reviewer'
  return reason
}

// ---------------------------------------------------------------------------
// Error description
// ---------------------------------------------------------------------------

export interface ErrorDescription {
  title: string
  message: string
  code: string | null
  items: string[]
}

export function describeError(error: unknown): ErrorDescription {
  if (error instanceof ApiError) {
    let title = 'Request failed'
    if (error.isNetwork) title = 'AgentMesh API unreachable'
    else if (error.status === 401) title = 'Operator authentication failed'
    else if (error.status === 403) title = 'Not allowed'
    else if (error.status === 404) title = 'Not found'
    else if (error.status === 409) title = 'Operation conflicts with current state'
    else if (error.status === 422) title = 'Validation failed'
    else if (error.status === 423) title = 'Blocked by emergency stop'
    else if (error.status >= 500) title = 'Server error'

    const items = error.validationIssues.map((issue) => {
      const location = (issue.loc ?? [])
        .filter((part) => part !== 'body')
        .map(String)
        .join('.')
      return `${location ? `${location}: ` : ''}${issue.msg ?? 'Invalid value'}`
    })
    return { title, message: error.message, code: error.code, items }
  }
  if (error instanceof Error) {
    return { title: 'Unexpected error', message: error.message, code: null, items: [] }
  }
  return { title: 'Unexpected error', message: String(error), code: null, items: [] }
}

/** Compact one-line value rendering for evidence/audit key-value tables. */
export function compactValue(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}
