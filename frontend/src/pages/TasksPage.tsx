import { useMemo, useState } from 'react'

import {
  getTask,
  listAudit,
  listTaskArtifacts,
  listTaskReviews,
} from '../api/client'
import {
  ROLE_LABEL,
  fixed,
  formatDateTime,
  humanizeExclusionReason,
  humanizeStatusReason,
  isActiveTask,
  shortId,
} from '../api/format'
import type {
  Artifact,
  ArtifactType,
  AssignmentRole,
  AuditEntry,
  Review,
  Task,
  TaskAssignment,
} from '../api/types'
import { ROLE_CAPABILITY } from '../api/types'
import { RequireOperator } from '../components/AuthGate'
import { ArtifactCard } from '../components/Artifacts'
import { AuditEntryList, AuditEntryRow } from '../components/AuditEntryView'
import { ReviewList } from '../components/Reviews'
import {
  AssignmentCard,
  PipelineView,
  TaskStatusBadge,
  attemptsByRole,
  latestByRole,
} from '../components/TaskViews'
import { Badge, Card, EmptyState, ErrorPanel, InlineNotice, LoadingPanel, PageHeader } from '../components/ui'
import { useAsyncResource } from '../hooks/useAsyncResource'
import { navigate } from '../hooks/useHashRoute'
import { useLive } from '../state/live'

const ARTIFACT_ORDER: Record<ArtifactType, number> = { research: 0, synthesis: 1, verification: 2 }

function sortArtifacts(artifacts: Artifact[]): Artifact[] {
  return [...artifacts].sort((a, b) => {
    const typeDelta = ARTIFACT_ORDER[a.artifact_type] - ARTIFACT_ORDER[b.artifact_type]
    if (typeDelta !== 0) return typeDelta
    return a.submitted_at.localeCompare(b.submitted_at) || a.id.localeCompare(b.id)
  })
}

function defaultTaskSelection(tasks: Task[]): Task | null {
  if (tasks.length === 0) return null
  const priority = (task: Task): number => {
    switch (task.status) {
      case 'awaiting_acceptance':
        return 0
      case 'in_progress':
      case 'assigned':
      case 'open':
      case 'blocked':
        return 1
      case 'completed':
        return 2
      case 'cancelled':
        return 3
    }
  }
  return [...tasks].sort((a, b) => {
    const delta = priority(a) - priority(b)
    if (delta !== 0) return delta
    return b.updated_at.localeCompare(a.updated_at) || b.id.localeCompare(a.id)
  })[0]
}

/** Sentences describing each chronological understudy replacement on the task. */
function rematchCallouts(assignments: TaskAssignment[]): string[] {
  const callouts: string[] = []
  for (const [role, attempts] of attemptsByRole(assignments)) {
    if (attempts.length < 2) continue
    const parts: string[] = []
    attempts.forEach((attempt, index) => {
      const label = `${ROLE_LABEL[role]} attempt ${index + 1}: ${attempt.agent_name}${
        attempt.is_understudy ? ' (understudy)' : ''
      } — ${attempt.status}`
      const detail =
        attempt.status === 'failed'
          ? ` (${humanizeStatusReason(attempt.status_reason)})`
          : attempt.status === 'cancelled' && attempt.status_reason
            ? ` (${attempt.status_reason})`
            : ''
      parts.push(`${label}${detail}`)
    })
    const hasUnderstudy = attempts.some((attempt) => attempt.is_understudy)
    callouts.push(
      `${ROLE_LABEL[role]} was attempted ${attempts.length} times${hasUnderstudy ? ' with an Understudy fallback' : ''}: ${parts.join(' → ')}.`,
    )
  }
  return callouts
}

function TaskListItem({
  task,
  selected,
}: {
  task: Task
  selected: boolean
}) {
  const latest = latestByRole(task.assignments)
  const attempts = attemptsByRole(task.assignments)
  const hasUnderstudy = task.assignments.some((assignment) => assignment.is_understudy)
  const extraAttempts = [...attempts.values()].reduce(
    (count, list) => count + Math.max(0, list.length - 1),
    0,
  )
  return (
    <a
      href={`#/tasks/${task.id}`}
      className={`task-list-item ${selected ? 'task-list-item-active' : ''}`.trim()}
      aria-current={selected ? 'true' : undefined}
    >
      <div className="task-list-item-head">
        <span className="task-list-title">{task.title}</span>
        <TaskStatusBadge status={task.status} />
      </div>
      <div className="task-list-meta">
        <span>Updated {formatDateTime(task.updated_at, 'short')}</span>
        {task.completed_at && <span>Completed {formatDateTime(task.completed_at, 'short')}</span>}
        {task.status === 'awaiting_acceptance' && <span>Awaiting human acceptance</span>}
      </div>
      <div className="task-list-roles">
        {latest.length === 0 ? (
          <span className="muted small">No assignments yet</span>
        ) : (
          latest.map((assignment) => (
            <span
              key={assignment.id}
              className={`role-status-chip role-status-${assignment.status}`}
              title={`${ROLE_LABEL[assignment.role]}: ${assignment.agent_name} (${assignment.status})`}
            >
              {assignment.role}: {assignment.agent_name}
              {assignment.is_understudy ? ' · understudy' : ''} · {assignment.status.replace('_', ' ')}
            </span>
          ))
        )}
      </div>
      {(hasUnderstudy || extraAttempts > 0) && (
        <div className="badge-row">
          {hasUnderstudy && <Badge tone="purple">Understudy rematch</Badge>}
          {extraAttempts > 0 && (
            <Badge tone="neutral">
              {extraAttempts} extra attempt{extraAttempts === 1 ? '' : 's'}
            </Badge>
          )}
        </div>
      )}
    </a>
  )
}

function RoleReportDetails({ task }: { task: Task }) {
  const report = task.assignment_report
  if (!report) {
    return (
      <p className="muted small">
        No backend assignment evaluation is stored on this task yet.
      </p>
    )
  }
  return (
    <div className="role-report-wrap">
      <dl className="kv-grid kv-tight">
        <div className="kv-item">
          <dt>Attempted at</dt>
          <dd>{formatDateTime(report.attempted_at)}</dd>
        </div>
        <div className="kv-item">
          <dt>Feasible</dt>
          <dd>{String(report.feasible)}</dd>
        </div>
        <div className="kv-item">
          <dt>Minimum trust</dt>
          <dd>{fixed(report.min_trust_score, 2)}</dd>
        </div>
        <div className="kv-item">
          <dt>Required permissions</dt>
          <dd>{report.required_permissions.join(', ') || '—'}</dd>
        </div>
        <div className="kv-item">
          <dt>Unfilled roles</dt>
          <dd>{report.unfilled_roles.length > 0 ? report.unfilled_roles.join(', ') : 'none'}</dd>
        </div>
        <div className="kv-item">
          <dt>Summary</dt>
          <dd>{report.summary}</dd>
        </div>
      </dl>

      <div className="role-report-grid">
        {report.roles.map((roleReport) => (
          <div key={roleReport.role} className="role-report">
            <div className="role-report-title">
              <strong>{ROLE_LABEL[roleReport.role]}</strong>{' '}
              <span className="muted small">· capability {roleReport.capability}</span>
            </div>
            <div className="small">
              <span className="muted">Selected:</span>{' '}
              {roleReport.selected_agent_id
                ? (roleReport.candidates.find((c) => c.agent_id === roleReport.selected_agent_id)?.name ??
                  shortId(roleReport.selected_agent_id))
                : 'none'}
            </div>
            <div className="small">
              <span className="muted">Eligible candidates:</span>{' '}
              {roleReport.candidates.length === 0
                ? 'none'
                : roleReport.candidates
                    .map((candidate) => `#${candidate.rank} ${candidate.name} (${fixed(candidate.score, 4)})`)
                    .join(', ')}
            </div>
            <div className="small">
              <span className="muted">Excluded ({roleReport.excluded.length}):</span>
              {roleReport.excluded.length === 0 ? (
                ' none'
              ) : (
                <ul className="plain-list small role-report-excluded">
                  {roleReport.excluded.map((excluded) => (
                    <li key={excluded.agent_id}>
                      {excluded.name} — {excluded.exclusion_reasons.map(humanizeExclusionReason).join('; ')}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

interface TaskDetailData {
  task: Task
  artifacts: Artifact[]
  reviews: Review[]
  taskAudit: AuditEntry[]
  taskAuditCapped: boolean
}

const TASK_HISTORY_ACTIONS = new Set([
  'task.created',
  'task.assigned',
  'task.assignment_failed',
  'submission.rejected',
  'task.rejected',
  'task.accepted',
  'task.unblocked',
  'task.status_changed',
])

function TaskDetailPanel({ taskId, token }: { taskId: string; token: string }) {
  const live = useLive()
  const agents = useMemo(() => live.agents ?? [], [live.agents])

  const resource = useAsyncResource<TaskDetailData>(
    async (signal) => {
      const [task, artifacts, reviews, audit] = await Promise.all([
        getTask(token, taskId, signal),
        listTaskArtifacts(token, taskId, signal),
        listTaskReviews(token, taskId, signal),
        listAudit(token, { taskId, limit: 500 }, signal),
      ])
      return {
        task,
        artifacts,
        reviews,
        taskAudit: audit.items,
        taskAuditCapped: audit.items.length >= 500,
      }
    },
    [token, taskId, live.tick],
  )

  const agentNames = useMemo(() => {
    const map = new Map<string, string>()
    for (const agent of agents) map.set(agent.id, agent.name)
    for (const assignment of resource.data?.task.assignments ?? []) {
      map.set(assignment.agent_id, assignment.agent_name)
    }
    return map
  }, [agents, resource.data])

  if (resource.data === null) {
    if (resource.error) {
      return <ErrorPanel title="Cannot load task details" error={resource.error} onRetry={resource.reload} />
    }
    return <LoadingPanel label="Loading task details, artifacts, reviews and audit trail…" />
  }

  const { task, artifacts, reviews, taskAudit, taskAuditCapped } = resource.data
  const sortedArtifacts = sortArtifacts(artifacts)
  const attempts = attemptsByRole(task.assignments)
  const callouts = rematchCallouts(task.assignments)
  const historyEntries = taskAudit.filter((entry) => TASK_HISTORY_ACTIONS.has(entry.action))
  const assignmentHistory = taskAudit.filter((entry) =>
    ['task.assigned', 'task.assignment_failed', 'submission.rejected', 'task.rejected', 'task.accepted'].includes(
      entry.action,
    ),
  )
  const assignmentById = new Map(task.assignments.map((assignment) => [assignment.id, assignment]))
  const roleOrder: AssignmentRole[] = ['scout', 'scribe', 'auditor']

  return (
    <div className="task-detail">
      {resource.error !== null && (
        <InlineNotice tone="warn" title="Detail refresh failed">
          {resource.error instanceof Error
            ? resource.error.message
            : 'The task detail could not be refreshed.'}{' '}
          Showing the last successfully loaded details.{' '}
          <button type="button" className="link-button" onClick={resource.reload}>
            Retry
          </button>
        </InlineNotice>
      )}

      <Card className="task-header-card">
        <div className="task-header-top">
          <div>
            <div className="badge-row">
              <TaskStatusBadge status={task.status} />
              <Badge tone="neutral">template: {task.template}</Badge>
              <Badge tone={task.auto_assign ? 'teal' : 'neutral'}>
                auto_assign {String(task.auto_assign)}
              </Badge>
              {task.assignments.some((assignment) => assignment.is_understudy) && (
                <Badge tone="purple">Understudy rematch recorded</Badge>
              )}
            </div>
            <h2 className="task-title">{task.title}</h2>
            {task.description && <p className="task-description">{task.description}</p>}
          </div>
        </div>

        {task.status === 'awaiting_acceptance' && (
          <InlineNotice tone="info" title="Awaiting human acceptance">
            All three roles have accepted artifacts. An operator accepts or rejects the deliverable
            through the operator API (<code>POST /api/v1/tasks/{shortId(task.id)}/accept</code> or{' '}
            <code>/reject</code>); reviews only become possible after the task is completed.
          </InlineNotice>
        )}
        {task.status === 'cancelled' && (
          <InlineNotice tone="warn" title="Task cancelled">
            Cancelled tasks keep their history and artifacts but cannot be assigned, accepted or
            reviewed. See the Human Oversight page for cancellation records.
          </InlineNotice>
        )}
        {task.blocked_by.length > 0 && (
          <InlineNotice tone="warn" title="Blocked by dependencies">
            Waiting on tasks: {task.blocked_by.map((id) => shortId(id)).join(', ')}.
          </InlineNotice>
        )}

        <dl className="kv-grid kv-tight">
          <div className="kv-item">
            <dt>Task ID</dt>
            <dd className="mono">{task.id}</dd>
          </div>
          <div className="kv-item">
            <dt>Created</dt>
            <dd>{formatDateTime(task.created_at)}</dd>
          </div>
          <div className="kv-item">
            <dt>Updated</dt>
            <dd>{formatDateTime(task.updated_at)}</dd>
          </div>
          <div className="kv-item">
            <dt>Completed</dt>
            <dd>{formatDateTime(task.completed_at)}</dd>
          </div>
          <div className="kv-item">
            <dt>Minimum trust</dt>
            <dd>{fixed(task.min_trust_score, 2)}</dd>
          </div>
          <div className="kv-item">
            <dt>Dependencies</dt>
            <dd>{task.depends_on.length > 0 ? task.depends_on.map((id) => shortId(id)).join(', ') : 'none'}</dd>
          </div>
        </dl>

        <div className="task-header-foot">
          <span className="muted small">Human oversight actions (cancel task, e-stop) live on the Human Oversight page.</span>
          <a className="btn btn-secondary btn-sm" href="#/oversight">
            Open Human Oversight
          </a>
        </div>
      </Card>

      <Card
        title="Artifact progression"
        subtitle="Scout research → Scribe synthesis → Auditor verification. Rejected attempts stay in the ledger next to the accepted artifacts."
      >
        <PipelineView artifacts={sortedArtifacts} agentNames={agentNames} />
        {artifacts.length === 0 && (
          <p className="muted small">
            No artifacts have been submitted for this task yet. Artifacts appear here as assigned
            agents submit signed work.
          </p>
        )}
      </Card>

      <Card
        title={`Artifacts & validation evidence (${sortedArtifacts.length})`}
        subtitle="Every attempt is listed in pipeline order. Each card shows the acceptance decision, deterministic validation checks, evidence, content and the exact API record."
      >
        {sortedArtifacts.length === 0 ? (
          <EmptyState title="No artifacts submitted yet">
            When the Scout, Scribe and Auditor submit work, their accepted and rejected artifacts
            appear here with full validation evidence.
          </EmptyState>
        ) : (
          <div className="artifact-list">
            {sortedArtifacts.map((artifact) => {
              const assignment = assignmentById.get(artifact.assignment_id)
              return (
                <ArtifactCard
                  key={artifact.id}
                  artifact={artifact}
                  agentName={agentNames.get(artifact.agent_id)}
                  understudy={assignment?.is_understudy ?? false}
                />
              )
            })}
          </div>
        )}
      </Card>

      <Card
        title="Participants, assignments & Understudy rematching"
        subtitle="All attempts in chronological order per role. A Scribe assigned after an earlier Scribe row is flagged is_understudy by the backend."
      >
        {callouts.length > 0 && (
          <div className="rematch-callout">
            <div className="rematch-callout-title">Understudy rematching on this task</div>
            <ul className="plain-list">
              {callouts.map((callout) => (
                <li key={callout}>{callout}</li>
              ))}
            </ul>
          </div>
        )}

        {task.assignments.length === 0 ? (
          <EmptyState title="No assignments yet">
            This task has no assigned agents. Auto-assignment runs when the task is created or
            explicitly assigned through <code>POST /api/v1/tasks/{shortId(task.id)}/assign</code>.
          </EmptyState>
        ) : (
          <div className="role-attempt-list">
            {roleOrder.map((role) => {
              const roleAttempts = attempts.get(role) ?? []
              if (roleAttempts.length === 0) return null
              return (
                <div key={role} className="role-attempt-group">
                  <div className="role-attempt-head">
                    <h3>
                      {ROLE_LABEL[role]} <span className="muted">· requires capability “{ROLE_CAPABILITY[role]}”</span>
                    </h3>
                    <Badge tone={roleAttempts.length > 1 ? 'purple' : 'neutral'}>
                      {roleAttempts.length} attempt{roleAttempts.length === 1 ? '' : 's'}
                    </Badge>
                  </div>
                  {roleAttempts.map((assignment, index) => (
                    <div key={assignment.id} className="role-attempt">
                      {index > 0 && (
                        <div className="rematch-connector" aria-label="Rematch after previous attempt">
                          <span className="rematch-connector-line" aria-hidden="true" />
                          <Badge tone="purple">
                            {assignment.is_understudy ? 'Understudy fallback assigned' : 'Replacement assigned'}
                          </Badge>
                        </div>
                      )}
                      <AssignmentCard assignment={assignment} />
                    </div>
                  ))}
                </div>
              )
            })}
          </div>
        )}

        <details className="nested-details">
          <summary>Latest backend assignment evaluation (task.assignment_report)</summary>
          <RoleReportDetails task={task} />
        </details>

        <details className="nested-details" open={assignmentHistory.length > 0 && assignmentHistory.length <= 6}>
          <summary>Assignment & rematch history from the audit trail ({assignmentHistory.length} entries)</summary>
          {assignmentHistory.length === 0 ? (
            <p className="muted small">No matching audit entries recorded yet.</p>
          ) : (
            <AuditEntryList entries={assignmentHistory} agentNames={agentNames} showTaskLink={false} />
          )}
        </details>
      </Card>

      <Card
        title={`Reviews for this task (${reviews.length})`}
        subtitle="Subjective, task-linked and anti-collusion weighted. Reviews never set trust directly and only exist after completion between completed participants."
        actions={
          <a className="btn btn-ghost btn-sm" href="#/trust">
            How reviews affect trust
          </a>
        }
      >
        <ReviewList
          reviews={reviews}
          agentNames={agentNames}
          showTask
          emptyText="No reviews have been submitted for this task yet."
        />
      </Card>

      <Card
        title={`Task audit trail (${historyEntries.length} lifecycle entries)`}
        subtitle="Chronological, hash-chained entries scoped to this task (task_id set). Expand any row for the full payload and chain hashes; the complete log lives on the Audit Log page."
      >
        {historyEntries.length === 0 ? (
          <EmptyState title="No task-scoped audit entries yet" />
        ) : (
          <details className="nested-details" open={historyEntries.length <= 10}>
            <summary>
              {historyEntries.length <= 10 ? 'Hide' : 'Show'} chronological task audit entries
              {taskAuditCapped ? ' (first 500 loaded)' : ''}
            </summary>
            <ol className="audit-list audit-list-compact">
              {historyEntries.map((entry) => (
                <AuditEntryRow key={entry.id} entry={entry} agentNames={agentNames} showTaskLink={false} />
              ))}
            </ol>
          </details>
        )}
      </Card>
    </div>
  )
}

function TasksContent({ initialTaskId }: { initialTaskId: string | null }) {
  const live = useLive()
  const tasks = useMemo(() => live.tasks ?? [], [live.tasks])
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'active' | 'completed' | 'cancelled'>('all')

  const selectedTask = useMemo(() => {
    if (initialTaskId) return tasks.find((task) => task.id === initialTaskId) ?? null
    return defaultTaskSelection(tasks)
  }, [initialTaskId, tasks])

  const filteredTasks = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return [...tasks]
      .filter((task) => {
        if (statusFilter === 'active' && !isActiveTask(task)) return false
        if (statusFilter === 'completed' && task.status !== 'completed') return false
        if (statusFilter === 'cancelled' && task.status !== 'cancelled') return false
        if (!needle) return true
        return `${task.title} ${task.description} ${task.id}`.toLowerCase().includes(needle)
      })
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at) || b.id.localeCompare(a.id))
  }, [query, statusFilter, tasks])

  const selectedMissing = initialTaskId !== null && selectedTask === null

  return (
    <>
      <PageHeader
        eyebrow="Live network"
        title="Task Explorer"
        description="Inspect a task end to end: status, selected participants and role assignments, the research → synthesis → verification artifact chain, rejection evidence and Understudy rematching."
        actions={
          <>
            <Badge tone="teal">{tasks.filter(isActiveTask).length} active</Badge>
            <Badge tone="green">{tasks.filter((task) => task.status === 'completed').length} completed</Badge>
            <Badge tone="neutral">{tasks.length} total</Badge>
          </>
        }
      />

      {tasks.length === 0 ? (
        <EmptyState title="No tasks in this database yet">
          Create a task through <code>POST /api/v1/tasks</code> (with <code>auto_assign=true</code>{' '}
          and the <code>verified_brief</code> template) or run{' '}
          <code>.\.venv\Scripts\python.exe -m workers.demo</code> against this database. To inspect
          a finished three-agent task immediately, open the static{' '}
          <a href="#/evidence/demo">Demo Run evidence</a>.
        </EmptyState>
      ) : (
        <div className="task-explorer">
          <aside className="task-list-panel" aria-label="Tasks">
            <div className="task-list-controls">
              <label className="field" htmlFor="task-search">
                <span className="field-label">Search tasks</span>
                <input
                  id="task-search"
                  type="search"
                  className="input"
                  placeholder="Title, description, ID…"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
              <div className="segmented" role="group" aria-label="Filter tasks by status">
                {(
                  [
                    ['all', `All (${tasks.length})`],
                    ['active', `Active (${tasks.filter(isActiveTask).length})`],
                    ['completed', `Completed (${tasks.filter((task) => task.status === 'completed').length})`],
                    ['cancelled', `Cancelled (${tasks.filter((task) => task.status === 'cancelled').length})`],
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={`segment ${statusFilter === value ? 'segment-active' : ''}`.trim()}
                    aria-pressed={statusFilter === value}
                    onClick={() => setStatusFilter(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            {filteredTasks.length === 0 ? (
              <p className="muted small task-list-empty">No tasks match the current filter.</p>
            ) : (
              <ul className="task-list">
                {filteredTasks.map((task) => (
                  <li key={task.id}>
                    <TaskListItem task={task} selected={selectedTask?.id === task.id} />
                  </li>
                ))}
              </ul>
            )}
          </aside>

          <div className="task-detail-column">
            {selectedMissing ? (
              <Card>
                <EmptyState title="Task not found in the live database">
                  No task with ID <code>{initialTaskId}</code> exists in the currently running
                  backend. It may belong to a different database, or the demo database may have been
                  regenerated with new IDs.{' '}
                  <button type="button" className="link-button" onClick={() => navigate('/tasks')}>
                    Open the default task selection
                  </button>
                  .
                </EmptyState>
              </Card>
            ) : selectedTask ? (
              <TaskDetailPanel key={selectedTask.id} taskId={selectedTask.id} token={live.effectiveToken ?? ''} />
            ) : (
              <Card>
                <EmptyState title="Select a task to inspect" />
              </Card>
            )}
          </div>
        </div>
      )}
    </>
  )
}

export function TasksPage({ initialTaskId = null }: { initialTaskId?: string | null }) {
  return (
    <RequireOperator pageName="Task Explorer">
      {() => <TasksContent initialTaskId={initialTaskId} />}
    </RequireOperator>
  )
}
