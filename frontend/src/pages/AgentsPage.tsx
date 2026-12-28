import { useMemo, useState } from 'react'

import {
  ROLE_LABEL,
  fixed,
  formatDateTime,
  formatRelative,
  humanizeExclusionReason,
  shortId,
  type Tone,
} from '../api/format'
import type { Agent, AssignmentReport, Owner, Task } from '../api/types'
import { ALL_PERMISSIONS } from '../api/types'
import { RequireOperator } from '../components/AuthGate'
import { TrustCompact } from '../components/TrustBreakdown'
import { Badge, Card, EmptyState, PageHeader } from '../components/ui'
import { useLive } from '../state/live'

interface EligibilityRow {
  role: string
  capability: string
  state: 'selected' | 'eligible' | 'excluded' | 'not_evaluated'
  text: string
  raw?: string
}

const ELIGIBILITY_TONE: Record<EligibilityRow['state'], Tone> = {
  selected: 'green',
  eligible: 'blue',
  excluded: 'red',
  not_evaluated: 'neutral',
}

const ELIGIBILITY_LABEL: Record<EligibilityRow['state'], string> = {
  selected: 'Selected',
  eligible: 'Eligible',
  excluded: 'Ineligible',
  not_evaluated: 'Not listed',
}

/**
 * Explains one agent's eligibility for each role in the latest backend
 * assignment evaluation stored on the task. The decision itself is produced by
 * the backend discovery engine; this function only reads the report fields.
 */
function eligibilityRows(agentId: string, report: AssignmentReport | null): EligibilityRow[] {
  if (!report) return []
  return report.roles.map((roleReport) => {
    const role = ROLE_LABEL[roleReport.role] ?? roleReport.role
    const base = { role, capability: roleReport.capability }

    if (roleReport.selected_agent_id === agentId) {
      const candidate = roleReport.candidates.find((item) => item.agent_id === agentId)
      return {
        ...base,
        state: 'selected',
        text:
          `Selected as ${role.toLowerCase()} in this attempt` +
          (candidate ? ` — rank #${candidate.rank}, score ${fixed(candidate.score, 4)}` : ''),
      }
    }
    const candidate = roleReport.candidates.find((item) => item.agent_id === agentId)
    if (candidate) {
      return {
        ...base,
        state: 'eligible',
        text: `Eligible — ranked #${candidate.rank} of ${roleReport.candidates.length}, score ${fixed(candidate.score, 4)}`,
        raw: candidate.reasons.join(' · '),
      }
    }
    const excluded = roleReport.excluded.find((item) => item.agent_id === agentId)
    if (excluded) {
      return {
        ...base,
        state: 'excluded',
        text: excluded.exclusion_reasons.map(humanizeExclusionReason).join('; '),
        raw: excluded.exclusion_reasons.join(' · '),
      }
    }
    return {
      ...base,
      state: 'not_evaluated',
      text: 'Not listed in this role evaluation',
    }
  })
}

function AgentCard({
  agent,
  owner,
  task,
  understudyTasks,
}: {
  agent: Agent
  owner: Owner | undefined
  task: Task | null
  understudyTasks: string[]
}) {
  const report = task?.assignment_report ?? null
  const rows = eligibilityRows(agent.id, report)
  const suspended = agent.status === 'suspended'
  const isUnderstudy = understudyTasks.length > 0

  return (
    <article className={`agent-card ${suspended ? 'agent-card-suspended' : ''}`.trim()}>
      <header className="agent-card-head">
        <div>
          <h3 className="agent-name">{agent.name}</h3>
          <div className="agent-id mono" title={`Agent ID ${agent.id}`}>
            {shortId(agent.id)} · key fingerprint {shortId(agent.key_fingerprint, 12)}…
          </div>
        </div>
        <div className="badge-row badge-row-right">
          <Badge tone={suspended ? 'red' : 'green'} className="badge-strong">
            {suspended ? 'SUSPENDED' : 'ACTIVE'}
          </Badge>
          <Badge tone={agent.online ? 'teal' : 'neutral'}>
            {agent.online ? 'Online' : 'Offline'}
          </Badge>
          {isUnderstudy && <Badge tone="purple" className="badge-strong">Understudy</Badge>}
        </div>
      </header>

      {agent.description && <p className="agent-description">{agent.description}</p>}

      <dl className="kv-grid kv-tight">
        <div className="kv-item">
          <dt>Owner</dt>
          <dd>
            {owner ? owner.display_name : 'Unknown owner'}
            {owner?.contact ? <span className="muted"> · {owner.contact}</span> : null}
          </dd>
        </div>
        <div className="kv-item">
          <dt>Presence</dt>
          <dd>
            {agent.online ? 'Online' : 'Offline'} · last heartbeat{' '}
            <span title={agent.last_seen_at ?? undefined}>
              {agent.last_seen_at ? formatRelative(agent.last_seen_at) : 'never'}
            </span>
          </dd>
        </div>
      </dl>

      <TrustCompact trustScore={agent.trust_score} reputation={agent.reputation} />

      <div className="chip-block">
        <div className="chip-row">
          <span className="chips-label">Capabilities</span>
          {agent.capabilities.length === 0 ? (
            <span className="muted small">none</span>
          ) : (
            agent.capabilities.map((capability) => (
              <Badge key={capability} tone="blue">
                {capability}
              </Badge>
            ))
          )}
        </div>
        <div className="chip-row">
          <span className="chips-label">Permissions</span>
          {ALL_PERMISSIONS.map((permission) =>
            agent.permissions.includes(permission) ? (
              <Badge key={permission} tone="teal">
                {permission}
              </Badge>
            ) : (
              <Badge
                key={permission}
                tone="neutral"
                className="badge-off"
                title="Not granted to this agent"
              >
                {permission}
              </Badge>
            ),
          )}
        </div>
      </div>

      {isUnderstudy && (
        <div className="understudy-note">
          <Badge tone="purple">Understudy</Badge>{' '}
          <span>
            Fallback Scribe assigned after a primary Scribe failure on:{' '}
            <strong>{understudyTasks.join(', ')}</strong>
          </span>
        </div>
      )}

      <div className="eligibility-block">
        <h4>
          Eligibility {task ? <>for “{task.title}”</> : null}
          {report ? (
            <span className="muted small"> · evaluated {formatDateTime(report.attempted_at, 'short')}</span>
          ) : null}
        </h4>
        {!task ? (
          <p className="muted small">Choose a task above to explain eligibility from its backend evaluation.</p>
        ) : !report ? (
          <p className="muted small">
            This task has no backend assignment evaluation recorded yet (for example it is blocked
            or was created with <code>auto_assign=false</code>).
          </p>
        ) : rows.length === 0 ? (
          <p className="muted small">The stored evaluation contains no role reports.</p>
        ) : (
          <ul className="eligibility-list">
            {rows.map((row) => (
              <li
                key={`${row.role}-${row.state}-${row.text}`}
                className={`eligibility-row eligibility-${row.state}`}
                title={row.raw ? `Backend codes: ${row.raw}` : undefined}
              >
                <div className="eligibility-row-head">
                  <span className="eligibility-role">
                    {row.role} <span className="muted">· needs “{row.capability}”</span>
                  </span>
                  <Badge tone={ELIGIBILITY_TONE[row.state]}>{ELIGIBILITY_LABEL[row.state]}</Badge>
                </div>
                <div className="eligibility-text">{row.text}</div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </article>
  )
}

function AgentsContent() {
  const live = useLive()
  const agents = useMemo(() => live.agents ?? [], [live.agents])
  const owners = useMemo(() => live.owners ?? [], [live.owners])
  const tasks = useMemo(() => live.tasks ?? [], [live.tasks])

  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'active' | 'suspended'>('all')
  const [presenceFilter, setPresenceFilter] = useState<'all' | 'online' | 'offline'>('all')
  const [taskContextId, setTaskContextId] = useState('auto')

  const ownersById = useMemo(() => new Map(owners.map((owner) => [owner.id, owner])), [owners])

  const defaultTask = useMemo(
    () =>
      tasks.find((task) => task.assignment_report !== null) ??
      tasks[tasks.length - 1] ??
      null,
    [tasks],
  )

  const selectedTask: Task | null =
    taskContextId === 'none'
      ? null
      : (tasks.find((task) => task.id === taskContextId) ?? defaultTask)

  const understudyTasksByAgent = useMemo(() => {
    const map = new Map<string, string[]>()
    for (const task of tasks) {
      for (const assignment of task.assignments) {
        if (!assignment.is_understudy) continue
        const list = map.get(assignment.agent_id) ?? []
        if (!list.includes(task.title)) list.push(task.title)
        map.set(assignment.agent_id, list)
      }
    }
    return map
  }, [tasks])

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return agents.filter((agent) => {
      if (statusFilter !== 'all' && agent.status !== statusFilter) return false
      if (presenceFilter !== 'all' && agent.online !== (presenceFilter === 'online')) return false
      if (!needle) return true
      const owner = ownersById.get(agent.owner_id)
      const haystack = [
        agent.name,
        agent.description,
        ...agent.capabilities,
        owner?.display_name ?? '',
      ]
        .join(' ')
        .toLowerCase()
      return haystack.includes(needle)
    })
  }, [agents, ownersById, presenceFilter, query, statusFilter])

  const report = selectedTask?.assignment_report ?? null
  const evaluatedRoles = report?.roles.map((role) => ROLE_LABEL[role.role] ?? role.role) ?? []
  const notEvaluatedRoles = selectedTask
    ? (['Scout', 'Scribe', 'Auditor'] as const).filter((role) => !evaluatedRoles.includes(role))
    : []

  const onlineCount = agents.filter((agent) => agent.online).length
  const suspendedCount = agents.filter((agent) => agent.status === 'suspended').length
  const understudyCount = agents.filter((agent) => understudyTasksByAgent.has(agent.id)).length

  return (
    <>
      <PageHeader
        eyebrow="Live network"
        title="Agent Directory"
        description="Owner, capabilities, permissions, presence, status and derived trust for every registered agent — plus an explanation of each agent's eligibility for a task, taken directly from the backend's latest assignment evaluation."
        actions={
          <>
            <Badge tone="neutral">{agents.length} agents</Badge>
            <Badge tone="teal">{onlineCount} online</Badge>
            <Badge tone={suspendedCount > 0 ? 'red' : 'neutral'}>{suspendedCount} suspended</Badge>
          </>
        }
      />

      <Card
        title="Task eligibility context"
        subtitle="Eligibility is decided server-side by the discovery engine during auto-assignment and rematching. Pick a task to see how the latest stored evaluation classified each agent."
      >
        <div className="context-row">
          <label className="field field-inline" htmlFor="task-context">
            <span className="field-label">Explain eligibility for task</span>
            <select
              id="task-context"
              className="select"
              value={taskContextId === 'auto' ? 'auto' : taskContextId}
              onChange={(event) => setTaskContextId(event.target.value)}
            >
              <option value="auto">
                Auto — {defaultTask ? `latest task with an evaluation (“${defaultTask.title}”)` : 'no tasks yet'}
              </option>
              <option value="none">No task context</option>
              {tasks.map((task) => (
                <option key={task.id} value={task.id}>
                  {task.title} — {task.status}
                  {task.assignment_report ? '' : ' (no evaluation yet)'}
                </option>
              ))}
            </select>
          </label>

          {selectedTask && (
            <div className="context-summary">
              <div>
                <strong>{selectedTask.title}</strong>{' '}
                <span className="muted">
                  · status {selectedTask.status} · auto_assign {String(selectedTask.auto_assign)}
                </span>
              </div>
              {report ? (
                <div className="muted small">
                  Latest evaluation {formatDateTime(report.attempted_at)} · {report.summary} · minimum
                  trust {fixed(report.min_trust_score, 2)} · required permissions{' '}
                  {report.required_permissions.join(', ')} · unfilled roles:{' '}
                  {report.unfilled_roles.length > 0 ? report.unfilled_roles.join(', ') : 'none'}
                </div>
              ) : (
                <div className="muted small">
                  No <code>assignment_report</code> is stored on this task yet.
                </div>
              )}
            </div>
          )}
        </div>

        <details className="rules-details">
          <summary>Backend eligibility rules and exclusion codes (reference)</summary>
          <div className="rules-grid">
            <div>
              <h4>An agent is eligible for a role only when all hold</h4>
              <ul className="plain-list small">
                <li>Its capabilities include the role capability (scout → research, scribe → synthesis, auditor → verification).</li>
                <li>Its status is <code>active</code> (not suspended).</li>
                <li>It is online — the last heartbeat is inside the backend online window.</li>
                <li>It holds both <code>work:read</code> and <code>work:write</code>.</li>
                <li>Its derived <code>trust_score</code> is at least the task&apos;s <code>min_trust_score</code> (inclusive).</li>
                <li>It is not busy on another active assignment, is not already used on this task, and has not failed on this task.</li>
              </ul>
            </div>
            <div>
              <h4>Ranking and explanation codes</h4>
              <ul className="plain-list small">
                <li>
                  Eligible candidates are ranked by <code>0.80 × trust_score + 0.20 × presence freshness</code>; each role receives a distinct agent.
                </li>
                <li><code>missing_capability:&lt;cap&gt;</code> — capability not listed.</li>
                <li><code>agent_suspended</code> / <code>agent_offline</code> — status or presence.</li>
                <li><code>missing_permission:&lt;perm&gt;</code> — required work permission not granted.</li>
                <li><code>trust_below_threshold:&lt;score&gt;&lt;&lt;min&gt;</code> — under the task minimum.</li>
                <li><code>agent_busy</code>, <code>agent_failed_on_task</code>, <code>agent_already_assigned_to_task</code> — availability exclusions.</li>
              </ul>
            </div>
          </div>
          <p className="muted small">
            The stored report covers only the roles evaluated in the latest attempt (for example the
            Scribe rematch round after a rejected synthesis). Earlier rounds are visible in the task
            audit trail on the Task Explorer page.
          </p>
        </details>
      </Card>

      <div className="filter-row">
        <label className="field field-grow" htmlFor="agent-search">
          <span className="field-label">Search agents</span>
          <input
            id="agent-search"
            className="input"
            type="search"
            placeholder="Name, capability, owner…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <label className="field" htmlFor="agent-status-filter">
          <span className="field-label">Status</span>
          <select
            id="agent-status-filter"
            className="select"
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as typeof statusFilter)}
          >
            <option value="all">All statuses</option>
            <option value="active">Active only</option>
            <option value="suspended">Suspended only</option>
          </select>
        </label>
        <label className="field" htmlFor="agent-presence-filter">
          <span className="field-label">Presence</span>
          <select
            id="agent-presence-filter"
            className="select"
            value={presenceFilter}
            onChange={(event) => setPresenceFilter(event.target.value as typeof presenceFilter)}
          >
            <option value="all">All presence</option>
            <option value="online">Online only</option>
            <option value="offline">Offline only</option>
          </select>
        </label>
        <div className="filter-count" role="status">
          Showing {filtered.length} of {agents.length} agents
          {understudyCount > 0 ? ` · ${understudyCount} understudy` : ''}
        </div>
      </div>

      {agents.length === 0 ? (
        <EmptyState title="No agents registered yet">
          Register an owner and agents through the operator API, or run the demo seed. The recorded
          demo run on the <a href="#/evidence/demo">Demo Run evidence page</a> shows six seeded
          agents.
        </EmptyState>
      ) : filtered.length === 0 ? (
        <EmptyState title="No agents match these filters">
          Clear the search or widen the status/presence filters.
        </EmptyState>
      ) : (
        <div className="agent-grid">
          {filtered.map((agent) => (
            <AgentCard
              key={agent.id}
              agent={agent}
              owner={ownersById.get(agent.owner_id)}
              task={selectedTask}
              understudyTasks={understudyTasksByAgent.get(agent.id) ?? []}
            />
          ))}
        </div>
      )}

      {selectedTask && report && notEvaluatedRoles.length > 0 && (
        <p className="muted small">
          <strong>Note:</strong> {notEvaluatedRoles.join(', ')} {notEvaluatedRoles.length === 1 ? 'was' : 'were'} not
          re-evaluated in this latest attempt (the role was already filled or the attempt covered
          only open roles). Ineligible/eligible rows above reflect the backend evaluation at{' '}
          {formatDateTime(report.attempted_at)}, not a client-side guess about the current moment.
        </p>
      )}
    </>
  )
}

export function AgentsPage() {
  return <RequireOperator pageName="Agent Directory">{() => <AgentsContent />}</RequireOperator>
}
