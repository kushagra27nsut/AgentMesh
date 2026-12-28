/* eslint-disable react-refresh/only-export-components */
import { useState } from 'react'

import {
  auditActionTone,
  compactValue,
  fixed,
  formatDateTime,
  shortId,
  signed,
  type Tone,
} from '../api/format'
import type { AuditEntryLike } from '../api/types'
import { Badge } from './ui'

export interface AuditSummaryItem {
  label: string
  value: string
  tone?: Tone
}

function clip(value: string, max = 140): string {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value
}

function textOf(value: unknown, max = 140): string {
  return clip(compactValue(value), max)
}

function agentLabel(value: unknown, agentNames?: Map<string, string>): string {
  if (typeof value !== 'string' || !value) return '—'
  return agentNames?.get(value) ?? shortId(value, 8)
}

/**
 * Compact, human-readable summary of an audit entry's `data` payload. The full
 * JSON payload is always available in the expandable details so nothing is
 * hidden by this presentation layer.
 */
export function summarizeAuditData(
  action: string,
  data: Record<string, unknown> | undefined,
  agentNames?: Map<string, string>,
): AuditSummaryItem[] {
  if (!data) return []
  const items: AuditSummaryItem[] = []
  const push = (label: string, value: string, tone?: Tone) => {
    if (value !== '' && value !== '—') items.push({ label, value, tone })
  }

  const summarizeChanges = (value: unknown): string => {
    if (typeof value !== 'object' || value === null) return textOf(value)
    const parts: string[] = []
    for (const [field, change] of Object.entries(value as Record<string, unknown>)) {
      if (typeof change === 'object' && change !== null && 'from' in change && 'to' in change) {
        const c = change as { from: unknown; to: unknown }
        parts.push(`${field}: ${textOf(c.from, 40)} → ${textOf(c.to, 40)}`)
      } else {
        parts.push(`${field}: ${textOf(change, 40)}`)
      }
    }
    return clip(parts.join('; '), 220)
  }

  switch (action) {
    case 'system.estop_activated':
    case 'system.estop_cleared': {
      push('reason', textOf(data.reason ?? 'no reason given'), data.reason ? 'red' : undefined)
      if (data.at) push('at', textOf(data.at, 32))
      break
    }
    case 'system.estop_blocked': {
      if (data.operation) push('blocked operation', textOf(data.operation), 'red')
      if (data.method || data.path) push('request', `${textOf(data.method, 10)} ${textOf(data.path, 70)}`)
      if (data.estop_reason) push('e-stop reason', textOf(data.estop_reason))
      break
    }
    case 'auth.failed': {
      push('reason', textOf(data.reason), 'amber')
      if (data.method || data.path) push('request', `${textOf(data.method, 10)} ${textOf(data.path, 70)}`)
      if (data.claimed_agent_id) push('claimed agent', textOf(data.claimed_agent_id, 16))
      break
    }
    case 'auth.permission_denied': {
      push('reason', textOf(data.reason), 'amber')
      if (data.permission) push('missing permission', textOf(data.permission), 'amber')
      break
    }
    case 'agent.registered': {
      if (data.name) push('name', textOf(data.name, 60))
      if (data.trust_score !== undefined) push('bootstrap trust', fixed(Number(data.trust_score), 4))
      if (data.capabilities) push('capabilities', textOf(data.capabilities, 60))
      if (data.permissions) push('permissions', textOf(data.permissions, 90))
      break
    }
    case 'agent.updated': {
      push('changes', summarizeChanges(data.changes), 'amber')
      if (data.target_agent_id) push('target', agentLabel(data.target_agent_id, agentNames))
      break
    }
    case 'owner.created': {
      if (data.display_name) push('owner', textOf(data.display_name, 80))
      if (data.contact) push('contact', textOf(data.contact, 80))
      break
    }
    case 'task.created': {
      if (data.title) push('title', textOf(data.title, 80))
      if (data.status) push('status', textOf(data.status))
      if (data.template) push('template', textOf(data.template))
      if (data.min_trust_score !== undefined) push('min trust', fixed(Number(data.min_trust_score), 2))
      break
    }
    case 'task.assigned': {
      const assignments = Array.isArray(data.assignments) ? data.assignments : []
      for (const raw of assignments) {
        if (typeof raw !== 'object' || raw === null) continue
        const a = raw as Record<string, unknown>
        const role = textOf(a.role)
        const understudy = a.is_understudy === true
        push(
          understudy ? 'understudy assigned' : 'assigned',
          `${role} → ${agentLabel(a.agent_id, agentNames)}${understudy ? ' (understudy)' : ''}`,
          understudy ? 'purple' : 'green',
        )
      }
      const report = data.report as Record<string, unknown> | undefined
      if (report && typeof report.summary === 'string') push('report', report.summary)
      break
    }
    case 'task.assignment_failed': {
      if (Array.isArray(data.unfilled_roles)) {
        push('unfilled roles', data.unfilled_roles.map(String).join(', ') || 'none', 'red')
      }
      const report = data.report as Record<string, unknown> | undefined
      if (report && typeof report.summary === 'string') push('report', report.summary)
      break
    }
    case 'task.status_changed': {
      push('status', `${textOf(data.from)} → ${textOf(data.to)}`, 'amber')
      if (data.cause) push('cause', textOf(data.cause))
      break
    }
    case 'assignment.updated': {
      if (data.role) push('role', textOf(data.role))
      push('assignment', `${textOf(data.from)} → ${textOf(data.to)}`, data.to === 'failed' ? 'red' : undefined)
      if (data.reason) push('reason', textOf(data.reason), 'red')
      break
    }
    case 'task.accepted': {
      push('task', `${textOf(data.from)} → ${textOf(data.to)}`, 'green')
      if (data.reason) push('reason', textOf(data.reason, 160))
      break
    }
    case 'task.rejected': {
      push('reason', textOf(data.reason), 'red')
      break
    }
    case 'task.cancelled': {
      push('task', `${textOf(data.from)} → cancelled`, 'amber')
      if (data.reason) push('reason', textOf(data.reason))
      break
    }
    case 'submission.accepted': {
      if (data.role) push('role', textOf(data.role))
      if (data.artifact_type) push('artifact', textOf(data.artifact_type))
      if (data.validator) push('validator', textOf(data.validator))
      if (data.sha256) push('sha256', `${shortId(String(data.sha256), 16)}…`)
      break
    }
    case 'submission.rejected': {
      if (data.role) push('role', textOf(data.role))
      if (data.artifact_type) push('artifact', textOf(data.artifact_type))
      if (data.validator) push('validator', textOf(data.validator))
      if (Array.isArray(data.errors)) push('errors', data.errors.map(String).join(', '), 'red')
      if (data.reason) push('reason', textOf(data.reason), 'red')
      break
    }
    case 'review.created': {
      push(
        'review',
        `${agentLabel(data.reviewer_agent_id, agentNames)} → ${agentLabel(data.reviewee_agent_id, agentNames)}`,
        'blue',
      )
      if (data.rating !== undefined) push('rating', `${String(data.rating)}/5`)
      if (data.weight !== undefined) push('weight', fixed(Number(data.weight), 2), 'purple')
      if (data.same_owner === true) push('anti-collusion', 'same owner ×0.25', 'amber')
      if (data.reciprocal === true) push('anti-collusion', 'reciprocal ×0.25', 'amber')
      break
    }
    case 'review.rejected': {
      push(
        'review',
        `${agentLabel(data.reviewer_agent_id, agentNames)} → ${agentLabel(data.reviewee_agent_id, agentNames)}`,
      )
      if (data.reason) push('reason', textOf(data.reason), 'red')
      break
    }
    case 'trust.updated': {
      push('agent', agentLabel(data.agent_id, agentNames))
      push('trust', `${fixed(Number(data.from), 4)} → ${fixed(Number(data.to), 4)}`, 'purple')
      if (data.reason) push('reason', textOf(data.reason))
      if (data.successes !== undefined || data.failures !== undefined) {
        push(
          'evidence',
          `${String(data.successes ?? 0)}✓ / ${String(data.failures ?? 0)}✗ · review adj ${signed(
            Number(data.review_adjustment ?? 0),
            4,
          )}`,
        )
      }
      break
    }
    default: {
      let count = 0
      for (const [key, value] of Object.entries(data)) {
        if (count >= 5) break
        if (value === null || value === undefined) continue
        if (typeof value === 'object') continue
        push(key.replace(/_/g, ' '), textOf(value, 90))
        count += 1
      }
    }
  }
  return items
}

function actorDisplay(actorId: string): string {
  if (!actorId) return 'unknown'
  if (actorId === 'operator' || actorId === 'workflow' || actorId === 'unknown') return actorId
  return shortId(actorId, 12)
}

/** One chronological audit entry row with expandable raw payload and chain hashes. */
export function AuditEntryRow({
  entry,
  agentNames,
  showTaskLink = true,
}: {
  entry: AuditEntryLike
  agentNames?: Map<string, string>
  showTaskLink?: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  const action = entry.action ?? 'unknown'
  const data = entry.data ?? {}
  const items = summarizeAuditData(action, data, agentNames)
  const actorId = entry.actor_id ?? 'unknown'
  const entityLabel = entry.entity_type
    ? `${entry.entity_type}${entry.entity_id ? ` ${shortId(entry.entity_id, 8)}` : ''}`
    : null

  return (
    <li className="audit-row">
      <div className="audit-row-top">
        <span className="audit-id">#{entry.id ?? '—'}</span>
        <time className="audit-time" dateTime={entry.ts} title={entry.ts}>
          {formatDateTime(entry.ts, 'short')}
        </time>
        <Badge tone={auditActionTone(action)} className="mono audit-action">
          {action}
        </Badge>
        <span className="audit-meta">
          <span className="muted">actor</span> {entry.actor_type ?? '—'}{' '}
          <code title={actorId}>{actorDisplay(actorId)}</code>
        </span>
        {entityLabel && (
          <span className="audit-meta">
            <span className="muted">entity</span> {entityLabel}
          </span>
        )}
        {entry.task_id &&
          (showTaskLink ? (
            <a className="audit-meta audit-task-link" href={`#/tasks/${entry.task_id}`}>
              task <code>{shortId(entry.task_id, 8)}</code>
            </a>
          ) : (
            <span className="audit-meta">
              task <code>{shortId(entry.task_id, 8)}</code>
            </span>
          ))}
      </div>

      {items.length > 0 && (
        <div className="audit-summary">
          {items.map((item, index) => (
            <span
              key={index}
              className={`audit-chip ${item.tone ? `audit-chip-${item.tone}` : ''}`.trim()}
            >
              <span className="audit-chip-label">{item.label}</span>
              <span className="audit-chip-value">{item.value}</span>
            </span>
          ))}
        </div>
      )}

      <div className="audit-row-foot">
        {entry.entry_hash && (
          <span className="hash-chip" title={`entry_hash ${entry.entry_hash}`}>
            entry_hash <code>{shortId(entry.entry_hash, 16)}…</code>
          </span>
        )}
        <button
          type="button"
          className="link-button"
          onClick={() => setExpanded((value) => !value)}
          aria-expanded={expanded}
        >
          {expanded ? 'Hide payload & hashes' : 'Event data & chain hashes'}
        </button>
      </div>

      {expanded && (
        <div className="audit-details">
          <dl className="kv-grid">
            <div className="kv-item">
              <dt>actor_id</dt>
              <dd className="mono">{actorId}</dd>
            </div>
            <div className="kv-item">
              <dt>entity</dt>
              <dd className="mono">
                {entry.entity_type ?? '—'} · {entry.entity_id ?? '—'}
              </dd>
            </div>
            <div className="kv-item">
              <dt>task_id</dt>
              <dd className="mono">{entry.task_id ?? '—'}</dd>
            </div>
            <div className="kv-item">
              <dt>ts</dt>
              <dd className="mono">{entry.ts ?? '—'}</dd>
            </div>
            <div className="kv-item kv-wide">
              <dt>prev_hash → entry_hash</dt>
              <dd className="mono hash-wrap">
                {entry.prev_hash ?? '—'} → {entry.entry_hash ?? '—'}
              </dd>
            </div>
          </dl>
          <pre className="json-pre">{JSON.stringify(data, null, 2)}</pre>
        </div>
      )}
    </li>
  )
}

export function AuditEntryList({
  entries,
  agentNames,
  showTaskLink = true,
}: {
  entries: AuditEntryLike[]
  agentNames?: Map<string, string>
  showTaskLink?: boolean
}) {
  return (
    <ol className="audit-list">
      {entries.map((entry, index) => (
        <AuditEntryRow
          key={`${entry.id ?? 'na'}-${index}`}
          entry={entry}
          agentNames={agentNames}
          showTaskLink={showTaskLink}
        />
      ))}
    </ol>
  )
}
