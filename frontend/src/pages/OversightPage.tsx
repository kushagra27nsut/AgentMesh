import { useMemo, useState } from 'react'

import {
  ApiError,
  activateEstop,
  cancelTask,
  resumeEstop,
  updateAgent,
} from '../api/client'
import {
  ROLE_LABEL,
  describeError,
  formatDateTime,
  formatRelative,
  isActiveTask,
  shortId,
} from '../api/format'
import type { Agent, Permission, Task } from '../api/types'
import { ALL_PERMISSIONS } from '../api/types'
import { RequireOperator } from '../components/AuthGate'
import { TaskStatusBadge, latestByRole } from '../components/TaskViews'
import {
  Badge,
  Card,
  ConfirmDialog,
  Dot,
  EmptyState,
  InlineNotice,
  PageHeader,
} from '../components/ui'
import { useLive } from '../state/live'

const REASON_MAX = 300

type Feedback = { tone: 'success' | 'danger' | 'info'; title: string; text: string }

type DialogState =
  | { kind: 'estop-activate'; reason: string }
  | { kind: 'estop-resume'; reason: string }
  | { kind: 'suspend'; agent: Agent }
  | { kind: 'reactivate'; agent: Agent }
  | { kind: 'cancel-task'; task: Task; reason: string }

function reasonError(value: string, required: boolean): string | null {
  const trimmed = value.trim()
  if (required && trimmed.length === 0) return 'A reason is required.'
  if (trimmed.length > REASON_MAX) return `Keep the reason at ${REASON_MAX} characters or fewer.`
  return null
}

function errorFeedback(error: unknown, action: string): Feedback {
  const description = describeError(error)
  let extra = ''
  if (error instanceof ApiError && error.isEstopBlocked) {
    extra =
      ' The emergency stop blocks this change. While it is active you can still cancel tasks, suspend agents, revoke permissions and resume operations.'
  } else if (error instanceof ApiError && error.isConflict) {
    extra = ' Refresh to see the latest backend state before trying again.'
  }
  return {
    tone: 'danger',
    title: `${action} failed${description.code ? ` (${description.code})` : ''}`,
    text: `${description.message}${description.items.length > 0 ? ` — ${description.items.join('; ')}` : ''}.${extra}`,
  }
}

// ---------------------------------------------------------------------------
// Agent oversight row
// ---------------------------------------------------------------------------

function AgentOversightRow({
  agent,
  ownerName,
  estopActive,
  busy,
  onSuspend,
  onReactivate,
  onTogglePermission,
}: {
  agent: Agent
  ownerName: string
  estopActive: boolean
  busy: boolean
  onSuspend: (agent: Agent) => void
  onReactivate: (agent: Agent) => void
  onTogglePermission: (agent: Agent, permission: Permission, grant: boolean) => void
}) {
  const suspended = agent.status === 'suspended'
  const current = useMemo(() => new Set(agent.permissions), [agent.permissions])
  const online = agent.online

  return (
    <article
      className={`oversight-agent ${suspended ? 'oversight-agent-suspended' : ''}`.trim()}
      aria-busy={busy}
    >
      <div className="oversight-agent-head">
        <div>
          <h3 className="oversight-agent-name">
            {agent.name}{' '}
            <Badge tone={suspended ? 'red' : 'green'} className="badge-strong">
              {suspended ? 'SUSPENDED' : 'ACTIVE'}
            </Badge>{' '}
            <Badge tone={online ? 'teal' : 'neutral'}>{online ? 'Online' : 'Offline'}</Badge>
          </h3>
          <div className="muted small">
            {ownerName} · <code title={agent.id}>{shortId(agent.id)}</code> · trust{' '}
            {agent.trust_score.toFixed(4)} · last heartbeat{' '}
            {agent.last_seen_at ? formatRelative(agent.last_seen_at) : 'never'}
          </div>
        </div>
        <div className="oversight-agent-actions">
          {suspended ? (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={busy || estopActive}
              title={
                estopActive
                  ? 'Reactivation is blocked while the emergency stop is active (HTTP 423). Resume operations first.'
                  : 'Set this agent back to active.'
              }
              onClick={() => onReactivate(agent)}
            >
              Reactivate agent
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-danger-outline btn-sm"
              disabled={busy}
              title="Suspend this agent. Suspension remains available during an emergency stop."
              onClick={() => onSuspend(agent)}
            >
              Suspend agent
            </button>
          )}
        </div>
      </div>

      <fieldset className="permission-fieldset" disabled={busy}>
        <legend className="chips-label">
          Permissions{' '}
          <span className="muted small">
            (checked = granted; changes apply immediately via PATCH /api/v1/agents/{'{id}'})
          </span>
        </legend>
        <div className="permission-options">
          {ALL_PERMISSIONS.map((permission) => {
            const granted = current.has(permission)
            const grantBlocked = estopActive && !granted
            const blocked = busy || grantBlocked
            return (
              <label
                key={permission}
                className={`permission-option ${granted ? 'permission-granted' : 'permission-missing'} ${
                  blocked ? 'permission-blocked' : ''
                }`.trim()}
                title={
                  grantBlocked
                    ? 'Granting a permission is blocked while the emergency stop is active (HTTP 423). Revoking remains available.'
                    : granted
                      ? `Revoke ${permission}`
                      : `Grant ${permission}`
                }
              >
                <input
                  type="checkbox"
                  checked={granted}
                  disabled={blocked}
                  onChange={(event) => onTogglePermission(agent, permission, event.target.checked)}
                  aria-label={`${permission} for ${agent.name}`}
                />
                <span className="mono">{permission}</span>
                <span className="permission-state">
                  {granted ? (estopActive ? 'revoke allowed' : 'granted') : grantBlocked ? 'grant blocked' : 'not granted'}
                </span>
              </label>
            )
          })}
        </div>
      </fieldset>
      {busy && (
        <div className="muted small" role="status">
          Applying change…
        </div>
      )}
    </article>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function OversightContent() {
  const live = useLive()
  const token = live.effectiveToken ?? ''
  const agents = live.agents ?? []
  const owners = useMemo(() => live.owners ?? [], [live.owners])
  const tasks = useMemo(() => live.tasks ?? [], [live.tasks])
  const status = live.status
  const estopActive = status?.estop_active === true

  const ownersById = useMemo(() => new Map(owners.map((owner) => [owner.id, owner])), [owners])

  const [activateReason, setActivateReason] = useState('')
  const [activateTouched, setActivateTouched] = useState(false)
  const [resumeReason, setResumeReason] = useState('')
  const [feedback, setFeedback] = useState<Feedback | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [dialog, setDialog] = useState<DialogState | null>(null)
  const [dialogError, setDialogError] = useState<unknown>(null)

  const activateValidation = reasonError(activateReason, true)
  const resumeValidation = reasonError(resumeReason, false)

  const cancellableTasks = useMemo(() => {
    const rank = (task: Task) => (isActiveTask(task) ? 0 : 1)
    return [...tasks].sort((a, b) => {
      const delta = rank(a) - rank(b)
      if (delta !== 0) return delta
      return b.updated_at.localeCompare(a.updated_at) || a.id.localeCompare(b.id)
    })
  }, [tasks])
  const openTaskCount = tasks.filter((task) => task.status !== 'completed' && task.status !== 'cancelled').length
  const suspendedCount = agents.filter((agent) => agent.status === 'suspended').length

  const closeDialog = () => {
    if (busyKey !== null) return
    setDialog(null)
    setDialogError(null)
  }

  const recordSuccess = (title: string, text: string) => {
    setFeedback({ tone: 'success', title, text })
  }

  const recordFailure = (error: unknown, action: string) => {
    setFeedback(errorFeedback(error, action))
    if (error instanceof ApiError && error.isAuth) void live.refreshAll()
  }

  // -------------------------------------------------------------------------
  // E-stop
  // -------------------------------------------------------------------------
  const openActivateDialog = () => {
    setActivateTouched(true)
    if (activateValidation) return
    setDialogError(null)
    setDialog({ kind: 'estop-activate', reason: activateReason.trim() })
  }

  const confirmActivate = async () => {
    if (dialog?.kind !== 'estop-activate') return
    setBusyKey('estop-activate')
    setDialogError(null)
    try {
      const next = await activateEstop(token, dialog.reason)
      live.applyStatus(next)
      setActivateReason('')
      setActivateTouched(false)
      setResumeReason('')
      setDialog(null)
      recordSuccess(
        next.estop_active ? 'Emergency stop activated' : 'Emergency stop already active',
        next.estop_active
          ? `Global stop recorded at ${formatDateTime(next.estop_at)} with reason “${next.estop_reason ?? ''}”. Protected work mutations are now refused with HTTP 423 and audited as system.estop_blocked. Task cancellation, agent suspension, permission revocation and resume remain available.`
          : 'The backend reported the stop was already active. Refresh to load the current state.',
      )
      await live.refreshAll()
    } catch (error) {
      setDialogError(error)
      recordFailure(error, 'Activating the emergency stop')
    } finally {
      setBusyKey(null)
    }
  }

  const openResumeDialog = () => {
    if (resumeValidation) {
      setFeedback({ tone: 'danger', title: 'Invalid resume reason', text: resumeValidation })
      return
    }
    setDialogError(null)
    setDialog({ kind: 'estop-resume', reason: resumeReason.trim() })
  }

  const confirmResume = async () => {
    if (dialog?.kind !== 'estop-resume') return
    setBusyKey('estop-resume')
    setDialogError(null)
    try {
      const next = await resumeEstop(token, dialog.reason || undefined)
      live.applyStatus(next)
      setResumeReason('')
      setDialog(null)
      recordSuccess(
        next.estop_active ? 'Emergency stop is still active' : 'Emergency stop cleared',
        next.estop_active
          ? 'The backend still reports the emergency stop as active. Refresh and try again.'
          : 'The operator explicitly cleared the global stop and system.estop_cleared was appended to the audit chain. Resuming does NOT restart stopped workers, re-assign agents, advance interrupted assignments or replay queued work — workers remain stopped until their operators restart them. Reactivation and permission grants are available again.',
      )
      await live.refreshAll()
    } catch (error) {
      setDialogError(error)
      recordFailure(error, 'Resuming operations')
    } finally {
      setBusyKey(null)
    }
  }

  // -------------------------------------------------------------------------
  // Tasks
  // -------------------------------------------------------------------------
  const confirmCancelTask = async () => {
    if (dialog?.kind !== 'cancel-task') return
    const { task, reason } = dialog
    if (reasonError(reason, false)) {
      setDialogError(new Error(reasonError(reason, false) ?? 'Invalid reason.'))
      return
    }
    setBusyKey(`task-${task.id}`)
    setDialogError(null)
    try {
      const updated = await cancelTask(token, task.id, reason.trim() || undefined)
      setDialog(null)
      recordSuccess(
        'Task cancelled',
        `“${updated.title}” (${shortId(updated.id)}) is now cancelled. Active assignments on the task were cancelled; completed and failed attempts, artifacts and audit history are preserved. The cancellation was audited as task.cancelled.`,
      )
      await live.refreshAll()
    } catch (error) {
      setDialogError(error)
      recordFailure(error, 'Cancelling the task')
    } finally {
      setBusyKey(null)
    }
  }

  // -------------------------------------------------------------------------
  // Agents
  // -------------------------------------------------------------------------
  const confirmSuspend = async () => {
    if (dialog?.kind !== 'suspend') return
    const { agent } = dialog
    setBusyKey(`agent-${agent.id}`)
    setDialogError(null)
    try {
      const updated = await updateAgent(token, agent.id, { status: 'suspended' })
      setDialog(null)
      recordSuccess(
        'Agent suspended',
        `“${updated.name}” is now suspended. The backend refuses its signed requests and eligibility checks exclude it with agent_suspended. The change was appended to the audit chain as agent.updated.`,
      )
      await live.refreshAll()
    } catch (error) {
      setDialogError(error)
      recordFailure(error, `Suspending ${agent.name}`)
    } finally {
      setBusyKey(null)
    }
  }

  const confirmReactivate = async () => {
    if (dialog?.kind !== 'reactivate') return
    const { agent } = dialog
    setBusyKey(`agent-${agent.id}`)
    setDialogError(null)
    try {
      const updated = await updateAgent(token, agent.id, { status: 'active' })
      setDialog(null)
      recordSuccess(
        'Agent reactivated',
        `“${updated.name}” is active again. It still needs a fresh heartbeat to appear online and pass presence checks. The change was appended to the audit chain as agent.updated.`,
      )
      await live.refreshAll()
    } catch (error) {
      setDialogError(error)
      recordFailure(error, `Reactivating ${agent.name}`)
    } finally {
      setBusyKey(null)
    }
  }

  const togglePermission = async (agent: Agent, permission: Permission, grant: boolean) => {
    const nextSet = new Set(agent.permissions)
    if (grant) nextSet.add(permission)
    else nextSet.delete(permission)
    const nextPermissions = ALL_PERMISSIONS.filter((item) => nextSet.has(item))
    setBusyKey(`agent-${agent.id}`)
    setFeedback(null)
    try {
      const updated = await updateAgent(token, agent.id, { permissions: nextPermissions })
      recordSuccess(
        grant ? 'Permission granted' : 'Permission revoked',
        `${permission} was ${grant ? 'granted to' : 'revoked from'} “${updated.name}”. Effective permissions are now: ${
          updated.permissions.length > 0 ? updated.permissions.join(', ') : 'none'
        }. The change was appended to the audit chain as agent.updated.`,
      )
      await live.refreshAll()
    } catch (error) {
      recordFailure(error, `${grant ? 'Granting' : 'Revoking'} ${permission} ${grant ? 'to' : 'from'} ${agent.name}`)
    } finally {
      setBusyKey(null)
    }
  }

  // -------------------------------------------------------------------------
  // Render
  // -------------------------------------------------------------------------
  return (
    <>
      <PageHeader
        eyebrow="Live network"
        title="Human Oversight"
        description="Operator safety controls. Every action on this page is an authenticated operator call to the existing API and is appended to the hash-chained audit log. Nothing here runs automatically."
        actions={
          <>
            <Badge tone={estopActive ? 'red' : 'green'} className="badge-strong badge-lg">
              {status === null ? 'E-STOP UNKNOWN' : estopActive ? 'E-STOP ACTIVE' : 'E-STOP OFF'}
            </Badge>
            <a className="btn btn-secondary btn-sm" href="#/audit">
              Open Audit Log
            </a>
          </>
        }
      />

      {status === null && (
        <InlineNotice tone="warn" title="Emergency-stop status is not available yet">
          {live.statusError ?? 'The public /api/v1/system/status endpoint has not answered.'} Refresh
          before using the controls below.
        </InlineNotice>
      )}

      {feedback && (
        <div
          className={`notice notice-${feedback.tone === 'danger' ? 'danger' : feedback.tone === 'success' ? 'success' : 'info'} oversight-feedback`}
          role={feedback.tone === 'danger' ? 'alert' : 'status'}
        >
          <div className="notice-body">
            <div className="notice-title">{feedback.title}</div>
            <div className="notice-text">{feedback.text}</div>
          </div>
          <div className="notice-actions">
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setFeedback(null)}>
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* ------------------------------------------------------------------ */}
      {/* Emergency stop                                                      */}
      {/* ------------------------------------------------------------------ */}
      <Card
        id="estop"
        className={`estop-control-card ${estopActive ? 'estop-control-active' : 'estop-control-ok'}`.trim()}
        title={
          <span className="estop-card-title">
            <Dot tone={estopActive ? 'red' : 'green'} /> Global emergency stop
          </span>
        }
        subtitle="A single backend flag. Activating it refuses protected work mutations with HTTP 423 while leaving safety actions available. Activation requires a reason; clearing requires an explicit operator action."
      >
        {estopActive ? (
          <div className="estop-panel estop-panel-active" role="alert">
            <div className="estop-panel-head">
              <span className="estop-panel-badge">EMERGENCY STOP ACTIVE</span>
              <span className="muted">
                since {formatDateTime(status?.estop_at)} ({formatRelative(status?.estop_at)})
              </span>
            </div>
            <div className="estop-reason-display">
              <span className="muted small">Operator reason</span>
              <blockquote>“{status?.estop_reason ?? 'no reason recorded'}”</blockquote>
            </div>
            <div className="estop-effects-grid">
              <div className="estop-effects-col estop-effects-allowed">
                <h4>Still available during the stop</h4>
                <ul className="plain-list small">
                  <li>Resume operations with an explicit operator action (below)</li>
                  <li>Cancel tasks on this page (audited as <code>task.cancelled</code>)</li>
                  <li>Suspend agents (audited as <code>agent.updated</code>)</li>
                  <li>Revoke permissions from agents (subset of current permissions)</li>
                  <li>Read every page, inspect artifacts and the audit log, verify the chain</li>
                </ul>
              </div>
              <div className="estop-effects-col estop-effects-blocked">
                <h4>Refused with HTTP 423 and audited as <code>system.estop_blocked</code></h4>
                <ul className="plain-list small">
                  <li>Registered agents&apos; signed work mutations: heartbeats, discovery, submissions, task accept/reject by agents, reviews</li>
                  <li>Operator task creation, assignment and acceptance/rejection of deliverables</li>
                  <li>Reactivating a suspended agent, granting permissions, changing policy limits or trust bootstrap values</li>
                </ul>
              </div>
            </div>
          </div>
        ) : (
          <div className="estop-panel estop-panel-ok">
            <div className="estop-panel-head">
              <span className="estop-panel-badge estop-panel-badge-ok">SYSTEM RUNNING</span>
              <span className="muted">
                No emergency stop in force · server time {formatDateTime(status?.server_time, 'short')}
              </span>
            </div>
            <p className="estop-panel-text">
              Activating the emergency stop immediately refuses protected work mutations across the
              backend with HTTP 423 and records the reason you enter here in the audit chain. It
              does not kill or restart worker processes by itself.
            </p>
          </div>
        )}

        <div className="estop-forms">
          {!estopActive && (
            <form
              className="estop-form"
              onSubmit={(event) => {
                event.preventDefault()
                openActivateDialog()
              }}
              noValidate
            >
              <label className="field" htmlFor="estop-reason">
                <span className="field-label">
                  Reason for activating the emergency stop <span className="required-mark">required</span>
                </span>
                <textarea
                  id="estop-reason"
                  className="textarea"
                  rows={2}
                  maxLength={REASON_MAX}
                  value={activateReason}
                  disabled={busyKey !== null}
                  onChange={(event) => setActivateReason(event.target.value)}
                  onBlur={() => setActivateTouched(true)}
                  placeholder="e.g. Suspicious submissions observed; halting all work mutations for investigation."
                  aria-invalid={activateTouched && activateValidation ? true : undefined}
                  aria-describedby="estop-reason-hint estop-reason-error"
                />
                <span className="field-hint-row">
                  <span id="estop-reason-hint" className="field-hint">
                    Stored verbatim as the e-stop reason (1–{REASON_MAX} characters) and returned by
                    the public status endpoint.
                  </span>
                  <span className="char-count">
                    {activateReason.trim().length}/{REASON_MAX}
                  </span>
                </span>
                {activateTouched && activateValidation && (
                  <span id="estop-reason-error" className="field-error" role="alert">
                    {activateValidation}
                  </span>
                )}
              </label>
              <div className="estop-form-actions">
                <button
                  type="button"
                  className="btn btn-danger btn-lg"
                  disabled={busyKey !== null || status === null}
                  onClick={openActivateDialog}
                >
                  Activate emergency stop…
                </button>
                <span className="muted small">
                  You will be asked to confirm. Activation is idempotent and audited as{' '}
                  <code>system.estop_activated</code>.
                </span>
              </div>
            </form>
          )}

          {estopActive && (
            <form
              className="estop-form estop-form-resume"
              onSubmit={(event) => {
                event.preventDefault()
                openResumeDialog()
              }}
              noValidate
            >
              <label className="field" htmlFor="resume-reason">
                <span className="field-label">
                  Optional note for clearing the emergency stop{' '}
                  <span className="muted">(not required)</span>
                </span>
                <textarea
                  id="resume-reason"
                  className="textarea"
                  rows={2}
                  maxLength={REASON_MAX}
                  value={resumeReason}
                  disabled={busyKey !== null}
                  onChange={(event) => setResumeReason(event.target.value)}
                  placeholder="e.g. Investigation complete; operator cleared the stop."
                  aria-describedby="resume-reason-hint"
                  aria-invalid={resumeValidation ? true : undefined}
                />
                <span className="field-hint-row">
                  <span id="resume-reason-hint" className="field-hint">
                    Recorded on the <code>system.estop_cleared</code> audit entry when provided.
                  </span>
                  <span className="char-count">
                    {resumeReason.trim().length}/{REASON_MAX}
                  </span>
                </span>
                {resumeValidation && (
                  <span className="field-error" role="alert">
                    {resumeValidation}
                  </span>
                )}
              </label>

              <div className="reset-warning" role="note">
                <strong>Resuming only clears the stop flag — it does not restart stopped workers.</strong>{' '}
                No worker process is launched, no agent is re-assigned, no interrupted assignment
                advances and no queued work is replayed. Workers stopped by the emergency stop stay
                stopped until their operator explicitly restarts them. Resume is available only
                through this explicit operator action (never automatic, never triggered by refresh
                or reset).
              </div>

              <div className="estop-form-actions">
                <button
                  type="button"
                  className="btn btn-primary btn-lg"
                  disabled={busyKey !== null}
                  onClick={openResumeDialog}
                >
                  Resume operations (clear e-stop)…
                </button>
                <span className="muted small">
                  You will be asked to confirm. Audited as <code>system.estop_cleared</code>.
                </span>
              </div>
            </form>
          )}
        </div>
      </Card>

      {estopActive && (
        <InlineNotice tone="warn" title="Emergency stop is active — blocked controls are marked below">
          Reactivation and permission grants are refused by the backend with HTTP 423 while the stop
          is active. Task cancellation, agent suspension and permission revocation remain available
          because they reduce or stop activity.
        </InlineNotice>
      )}

      <div className="two-col oversight-two-col">
        {/* ---------------------------------------------------------------- */}
        {/* Tasks                                                            */}
        {/* ---------------------------------------------------------------- */}
        <Card
          title="Task cancellation"
          subtitle="Cancelling sets the task to cancelled and cancels its active assignments. Completed and failed attempts, artifacts, reviews and audit history are kept. Available during an emergency stop."
          actions={<Badge tone={openTaskCount > 0 ? 'amber' : 'neutral'}>{openTaskCount} cancellable</Badge>}
        >
          {cancellableTasks.length === 0 ? (
            <EmptyState title="No tasks in this database yet">
              Nothing to cancel. Create a task through the API, or run the demo seed against a fresh
              database.
            </EmptyState>
          ) : (
            <ul className="oversight-task-list">
              {cancellableTasks.map((task) => {
                const terminal = task.status === 'completed' || task.status === 'cancelled'
                const activeAssignments = task.assignments.filter(
                  (assignment) => assignment.status === 'assigned' || assignment.status === 'in_progress',
                )
                const latest = latestByRole(task.assignments)
                return (
                  <li
                    key={task.id}
                    className={`oversight-task ${terminal ? 'oversight-task-terminal' : ''}`.trim()}
                  >
                    <div className="oversight-task-main">
                      <div className="oversight-task-title-row">
                        <a className="task-link" href={`#/tasks/${task.id}`}>
                          {task.title}
                        </a>
                        <TaskStatusBadge status={task.status} />
                      </div>
                      <div className="muted small">
                        <code title={task.id}>{shortId(task.id)}</code> · updated{' '}
                        {formatDateTime(task.updated_at, 'short')}
                        {task.completed_at ? ` · completed ${formatDateTime(task.completed_at, 'short')}` : ''}
                      </div>
                      <div className="oversight-task-roles muted small">
                        {latest.length === 0
                          ? 'No assignments'
                          : latest
                              .map(
                                (assignment) =>
                                  `${ROLE_LABEL[assignment.role]}: ${assignment.agent_name}${
                                    assignment.is_understudy ? ' (understudy)' : ''
                                  } — ${assignment.status.replace('_', ' ')}`,
                              )
                              .join(' · ')}
                        {activeAssignments.length > 0
                          ? ` · ${activeAssignments.length} active assignment${activeAssignments.length === 1 ? '' : 's'} will be cancelled`
                          : ''}
                      </div>
                    </div>
                    <div className="oversight-task-action">
                      {terminal ? (
                        <span className="muted small">
                          {task.status === 'completed' ? 'Completed — cannot be cancelled' : 'Already cancelled'}
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-danger-outline btn-sm"
                          disabled={busyKey !== null}
                          onClick={() => {
                            setDialogError(null)
                            setDialog({ kind: 'cancel-task', task, reason: '' })
                          }}
                        >
                          Cancel task…
                        </button>
                      )}
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </Card>

        {/* ---------------------------------------------------------------- */}
        {/* Agents                                                           */}
        {/* ---------------------------------------------------------------- */}
        <Card
          title="Agents: suspension & permissions"
          subtitle="Suspending an agent or revoking permissions stops it from doing work and takes effect immediately. Reactivation and permission grants are blocked while the emergency stop is active."
          actions={
            <Badge tone={suspendedCount > 0 ? 'red' : 'neutral'}>
              {suspendedCount} suspended · {agents.length} total
            </Badge>
          }
        >
          {agents.length === 0 ? (
            <EmptyState title="No agents registered yet">
              Register owners and agents through the operator API, or run the demo seed.
            </EmptyState>
          ) : (
            <div className="oversight-agent-list">
              {agents.map((agent) => (
                <AgentOversightRow
                  key={agent.id}
                  agent={agent}
                  ownerName={ownersById.get(agent.owner_id)?.display_name ?? 'Unknown owner'}
                  estopActive={estopActive}
                  busy={busyKey !== null}
                  onSuspend={(target) => {
                    setDialogError(null)
                    setDialog({ kind: 'suspend', agent: target })
                  }}
                  onReactivate={(target) => {
                    setDialogError(null)
                    setDialog({ kind: 'reactivate', agent: target })
                  }}
                  onTogglePermission={(target, permission, grant) => {
                    void togglePermission(target, permission, grant)
                  }}
                />
              ))}
            </div>
          )}
        </Card>
      </div>

      <Card
        title="What gets audited"
        subtitle="Every control on this page writes to the same hash-chained audit log shown on the Audit Log page."
      >
        <div className="oversight-audit-grid">
          <div>
            <h4>Oversight actions</h4>
            <ul className="plain-list small">
              <li>
                <code>system.estop_activated</code> — operator, reason, timestamp
              </li>
              <li>
                <code>system.estop_cleared</code> — operator, optional reason, timestamp
              </li>
              <li>
                <code>system.estop_blocked</code> — operation, method, path, e-stop reason, timestamp
              </li>
              <li>
                <code>task.cancelled</code> — previous status, optional reason, cancelled assignment IDs
              </li>
              <li>
                <code>agent.updated</code> — target agent with <code>from</code> → <code>to</code> changes
              </li>
            </ul>
          </div>
          <div>
            <h4>Chain state right now</h4>
            <div className="badge-row">
              {live.auditVerify ? (
                <Badge tone={live.auditVerify.valid ? 'green' : 'red'} className="badge-strong">
                  {live.auditVerify.valid ? 'CHAIN VALID' : 'CHAIN INVALID'}
                </Badge>
              ) : (
                <Badge>verification pending</Badge>
              )}
              {live.auditVerify && (
                <span className="muted small">{live.auditVerify.checked} entries verified on last refresh</span>
              )}
            </div>
            <p className="muted small">
              After each action the console immediately refreshes status, agents, tasks and audit
              verification. The chain is never modified or repaired from the browser.
            </p>
            <div className="link-row">
              <a className="btn btn-secondary btn-sm" href="#/audit">
                Inspect Audit Log
              </a>
              <a className="btn btn-ghost btn-sm" href="#/tasks">
                Inspect tasks
              </a>
            </div>
          </div>
        </div>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Confirmation dialogs                                                */}
      {/* ------------------------------------------------------------------ */}
      <ConfirmDialog
        open={dialog?.kind === 'estop-activate'}
        title="Activate the global emergency stop?"
        confirmLabel="Activate emergency stop"
        cancelLabel="Keep running"
        tone="danger"
        busy={busyKey === 'estop-activate'}
        onConfirm={() => void confirmActivate()}
        onCancel={closeDialog}
      >
        {dialog?.kind === 'estop-activate' && (
          <>
            <p>
              This sends <code>POST /api/v1/system/estop</code> with your reason. Protected work
              mutations across the backend will be refused with HTTP 423 until an operator
              explicitly resumes.
            </p>
            <div className="dialog-reason">
              <span className="muted small">Reason recorded in the audit chain</span>
              <blockquote>{dialog.reason}</blockquote>
            </div>
            <p className="muted small">
              Worker processes are not killed or restarted by this flag. Reads, task cancellation,
              agent suspension, permission revocation and resume remain available.
            </p>
            {dialogError !== null && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">{describeError(dialogError).title}</div>
                  <div className="notice-text">{describeError(dialogError).message}</div>
                </div>
              </div>
            )}
          </>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'estop-resume'}
        title="Resume operations and clear the emergency stop?"
        confirmLabel="Resume operations"
        cancelLabel="Stay stopped"
        tone="primary"
        busy={busyKey === 'estop-resume'}
        onConfirm={() => void confirmResume()}
        onCancel={closeDialog}
      >
        {dialog?.kind === 'estop-resume' && (
          <>
            <p>
              This sends <code>POST /api/v1/system/estop/resume</code> as an explicit operator
              action and frees protected mutations again.
            </p>
            <div className="reset-warning" role="note">
              <strong>Resuming does not restart stopped workers.</strong> It only flips the global
              flag back off and writes <code>system.estop_cleared</code>. Workers stay stopped until
              their operator restarts them; no assignment or task advances automatically.
            </div>
            {dialog.reason && (
              <div className="dialog-reason">
                <span className="muted small">Optional note recorded on the audit entry</span>
                <blockquote>{dialog.reason}</blockquote>
              </div>
            )}
            {dialogError !== null && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">{describeError(dialogError).title}</div>
                  <div className="notice-text">{describeError(dialogError).message}</div>
                </div>
              </div>
            )}
          </>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'suspend'}
        title={dialog?.kind === 'suspend' ? `Suspend ${dialog.agent.name}?` : 'Suspend agent?'}
        confirmLabel="Suspend agent"
        tone="danger"
        busy={busyKey !== null}
        onConfirm={() => void confirmSuspend()}
        onCancel={closeDialog}
      >
        {dialog?.kind === 'suspend' && (
          <>
            <p>
              Sets this agent&apos;s status to <code>suspended</code>. Signed requests from the agent
              will be refused and discovery/assignment excludes it with the reason{' '}
              <code>agent_suspended</code>. Permissions stay stored as they are and can still be
              revoked.
            </p>
            {dialogError !== null && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">{describeError(dialogError).title}</div>
                  <div className="notice-text">{describeError(dialogError).message}</div>
                </div>
              </div>
            )}
          </>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'reactivate'}
        title={dialog?.kind === 'reactivate' ? `Reactivate ${dialog.agent.name}?` : 'Reactivate agent?'}
        confirmLabel="Reactivate agent"
        tone="primary"
        busy={busyKey !== null}
        onConfirm={() => void confirmReactivate()}
        onCancel={closeDialog}
      >
        {dialog?.kind === 'reactivate' && (
          <>
            <p>
              Sets this agent&apos;s status back to <code>active</code>. Reactivation does not revive
              stopped worker processes; the agent must heartbeat again to become online.
            </p>
            {dialogError !== null && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">{describeError(dialogError).title}</div>
                  <div className="notice-text">{describeError(dialogError).message}</div>
                </div>
              </div>
            )}
          </>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'cancel-task'}
        title={dialog?.kind === 'cancel-task' ? `Cancel task “${dialog.task.title}”?` : 'Cancel task?'}
        confirmLabel="Cancel this task"
        cancelLabel="Keep task"
        tone="danger"
        busy={dialog?.kind === 'cancel-task' && busyKey === `task-${dialog.task.id}`}
        onConfirm={() => void confirmCancelTask()}
        onCancel={closeDialog}
      >
        {dialog?.kind === 'cancel-task' && (
          <>
            <p>
              This sets the task to <code>cancelled</code> and cancels any active assignments.
              Completed and failed attempts, artifacts, reviews and audit history are preserved. A
              cancelled task cannot be assigned, accepted or reviewed. This remains available during
              an emergency stop.
            </p>
            <label className="field" htmlFor="cancel-task-reason">
              <span className="field-label">
                Optional cancellation reason <span className="muted">(max {REASON_MAX} characters)</span>
              </span>
              <textarea
                id="cancel-task-reason"
                className="textarea"
                rows={2}
                maxLength={REASON_MAX}
                value={dialog.reason}
                disabled={busyKey !== null}
                onChange={(event) =>
                  setDialog({ kind: 'cancel-task', task: dialog.task, reason: event.target.value })
                }
                placeholder="e.g. Duplicate request; stopping work on this task."
              />
            </label>
            {dialogError !== null && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">{describeError(dialogError).title}</div>
                  <div className="notice-text">{describeError(dialogError).message}</div>
                </div>
              </div>
            )}
          </>
        )}
      </ConfirmDialog>
    </>
  )
}

export function OversightPage() {
  return <RequireOperator pageName="Human Oversight">{() => <OversightContent />}</RequireOperator>
}
