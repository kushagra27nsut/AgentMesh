/* eslint-disable react-refresh/only-export-components */
import {
  ARTIFACT_TYPE_LABEL,
  ASSIGNMENT_STATUS_TONE,
  ROLE_DESCRIPTION,
  ROLE_LABEL,
  TASK_STATUS_LABEL,
  TASK_STATUS_TONE,
  fixed,
  formatDateTime,
  humanizeStatusReason,
  shortId,
} from '../api/format'
import type {
  Artifact,
  ArtifactType,
  AssignmentRole,
  TaskAssignment,
  TaskStatus,
} from '../api/types'
import { ROLE_CAPABILITY, ROLE_ORDER } from '../api/types'
import { Badge } from './ui'

export function TaskStatusBadge({ status }: { status: TaskStatus }) {
  return <Badge tone={TASK_STATUS_TONE[status]}>{TASK_STATUS_LABEL[status]}</Badge>
}

export function AssignmentStatusBadge({ status }: { status: TaskAssignment['status'] }) {
  return <Badge tone={ASSIGNMENT_STATUS_TONE[status]}>{status.replace('_', ' ')}</Badge>
}

export function sortAssignments(assignments: TaskAssignment[]): TaskAssignment[] {
  return [...assignments].sort((a, b) => {
    const roleDelta = ROLE_ORDER[a.role] - ROLE_ORDER[b.role]
    if (roleDelta !== 0) return roleDelta
    const assignedDelta = a.assigned_at.localeCompare(b.assigned_at)
    if (assignedDelta !== 0) return assignedDelta
    return a.id.localeCompare(b.id)
  })
}

/** All attempts per role in chronological order (primary first, then fallbacks). */
export function attemptsByRole(assignments: TaskAssignment[]): Map<AssignmentRole, TaskAssignment[]> {
  const grouped = new Map<AssignmentRole, TaskAssignment[]>()
  for (const assignment of sortAssignments(assignments)) {
    const list = grouped.get(assignment.role) ?? []
    list.push(assignment)
    grouped.set(assignment.role, list)
  }
  return grouped
}

/** Latest attempt per role (the one that currently represents the role). */
export function latestByRole(assignments: TaskAssignment[]): TaskAssignment[] {
  const grouped = attemptsByRole(assignments)
  return [...grouped.values()].map((attempts) => attempts[attempts.length - 1]).sort(
    (a, b) => ROLE_ORDER[a.role] - ROLE_ORDER[b.role],
  )
}

/** One role card describing the chronological attempts, highlighting understudies. */
export function AssignmentCard({ assignment }: { assignment: TaskAssignment }) {
  return (
    <article
      className={`assignment-card ${assignment.is_understudy ? 'assignment-understudy' : ''} ${
        assignment.status === 'failed' ? 'assignment-failed' : ''
      }`.trim()}
    >
      <div className="assignment-head">
        <div className="badge-row">
          <Badge tone="blue">{ROLE_LABEL[assignment.role]}</Badge>
          {assignment.is_understudy && <Badge tone="purple">Understudy</Badge>}
          <AssignmentStatusBadge status={assignment.status} />
        </div>
        <div className="assignment-agent">
          <strong>{assignment.agent_name}</strong>{' '}
          <code title={assignment.agent_id}>{shortId(assignment.agent_id)}</code>
        </div>
      </div>

      <div className="assignment-role-note">{ROLE_DESCRIPTION[assignment.role]}</div>

      <dl className="kv-grid kv-tight">
        <div className="kv-item">
          <dt>Match score</dt>
          <dd>{fixed(assignment.match_score, 4)}</dd>
        </div>
        <div className="kv-item">
          <dt>Assigned</dt>
          <dd>{formatDateTime(assignment.assigned_at)}</dd>
        </div>
        <div className="kv-item">
          <dt>Started</dt>
          <dd>{formatDateTime(assignment.started_at)}</dd>
        </div>
        <div className="kv-item">
          <dt>Completed</dt>
          <dd>{formatDateTime(assignment.completed_at)}</dd>
        </div>
      </dl>

      {assignment.status_reason && (
        <div className="assignment-reason">
          <span className="muted">Status reason</span>{' '}
          <code className="code-chip code-chip-danger">{assignment.status_reason}</code>
          <div>{humanizeStatusReason(assignment.status_reason)}</div>
        </div>
      )}

      <details className="factor-details">
        <summary>Match factors ({assignment.match_factors.length})</summary>
        <table className="data-table compact-table">
          <thead>
            <tr>
              <th>Factor</th>
              <th>Value</th>
              <th>Weight</th>
              <th>Contribution</th>
            </tr>
          </thead>
          <tbody>
            {assignment.match_factors.map((factor) => (
              <tr key={factor.name}>
                <td>
                  <code>{factor.name}</code>
                  <div className="muted small">{factor.description}</div>
                </td>
                <td>{fixed(factor.value, 4)}</td>
                <td>{fixed(factor.weight, 2)}</td>
                <td>{fixed(factor.contribution, 4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </article>
  )
}

const PIPELINE_STAGES: ReadonlyArray<{ type: ArtifactType; role: AssignmentRole; step: string }> = [
  { type: 'research', role: 'scout', step: '1' },
  { type: 'synthesis', role: 'scribe', step: '2' },
  { type: 'verification', role: 'auditor', step: '3' },
]

function artifactsFor(artifacts: Artifact[], type: ArtifactType) {
  const matching = artifacts
    .filter((artifact) => artifact.artifact_type === type)
    .sort((a, b) => a.submitted_at.localeCompare(b.submitted_at) || a.id.localeCompare(b.id))
  return {
    accepted: matching.filter((artifact) => artifact.status === 'accepted'),
    rejected: matching.filter((artifact) => artifact.status === 'rejected'),
  }
}

export function PipelineView({
  artifacts,
  agentNames,
}: {
  artifacts: Artifact[]
  agentNames: Map<string, string>
}) {
  return (
    <div className="pipeline" aria-label="Research to synthesis to verification artifact progression">
      {PIPELINE_STAGES.map((stage, index) => {
        const { accepted, rejected } = artifactsFor(artifacts, stage.type)
        const state =
          accepted.length > 0
            ? { label: 'Accepted', tone: 'green' as const }
            : rejected.length > 0
              ? { label: 'Attempt rejected', tone: 'red' as const }
              : { label: 'Not submitted yet', tone: 'neutral' as const }
        return (
          <div key={stage.type} className="pipeline-piece">
            {index > 0 && (
              <div className="pipeline-arrow" aria-hidden="true">
                →
              </div>
            )}
            <div className={`pipeline-stage pipeline-${state.tone}`}>
              <div className="pipeline-stage-head">
                <span className="pipeline-step">Step {stage.step}</span>
                <Badge tone={state.tone}>{state.label}</Badge>
              </div>
              <div className="pipeline-stage-title">{ARTIFACT_TYPE_LABEL[stage.type]}</div>
              <div className="pipeline-stage-role">
                {ROLE_LABEL[stage.role]} · capability “{ROLE_CAPABILITY[stage.role]}”
              </div>
              <ul className="pipeline-artifacts">
                {accepted.map((artifact) => (
                  <li key={artifact.id} className="pipeline-artifact pipeline-artifact-accepted">
                    <Badge tone="green">ACCEPTED</Badge>{' '}
                    <span>
                      {agentNames.get(artifact.agent_id) ?? shortId(artifact.agent_id)}
                      {artifact.hash_valid ? '' : ' · hash mismatch'}
                    </span>
                  </li>
                ))}
                {rejected.map((artifact) => (
                  <li key={artifact.id} className="pipeline-artifact pipeline-artifact-rejected">
                    <Badge tone="red">REJECTED</Badge>{' '}
                    <span>
                      {agentNames.get(artifact.agent_id) ?? shortId(artifact.agent_id)} ·{' '}
                      {artifact.validation.errors.join(', ') || artifact.rejection_reason || 'rejected'}
                    </span>
                  </li>
                ))}
                {accepted.length === 0 && rejected.length === 0 && (
                  <li className="pipeline-artifact pipeline-artifact-empty">
                    Waiting for an accepted artifact.
                  </li>
                )}
              </ul>
              <div className="pipeline-stage-foot">
                {accepted.length} accepted · {rejected.length} rejected attempt
                {rejected.length === 1 ? '' : 's'}
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}
