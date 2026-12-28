import {
  TASK_STATUS_LABEL,
  TASK_STATUS_TONE,
  fixed,
  formatDateTime,
  formatRelative,
  isActiveTask,
} from '../api/format'
import type { Agent, Task, TaskStatus } from '../api/types'
import { RequireOperator } from '../components/AuthGate'
import { TaskStatusBadge, latestByRole } from '../components/TaskViews'
import { Badge, Card, Dot, EmptyState, Meter, PageHeader } from '../components/ui'
import { useLive } from '../state/live'

const STATUS_ORDER: readonly TaskStatus[] = [
  'blocked',
  'open',
  'assigned',
  'in_progress',
  'awaiting_acceptance',
  'completed',
  'cancelled',
]

function Metric({
  label,
  value,
  sub,
  tone = 'neutral',
  href,
}: {
  label: string
  value: string | number
  sub?: string
  tone?: 'neutral' | 'green' | 'red' | 'teal' | 'purple' | 'blue' | 'amber'
  href?: string
}) {
  const inner = (
    <>
      <div className="metric-label">{label}</div>
      <div className={`metric-value metric-${tone}`}>{value}</div>
      {sub && <div className="metric-sub">{sub}</div>}
    </>
  )
  return href ? (
    <a className="metric metric-link" href={href}>
      {inner}
    </a>
  ) : (
    <div className="metric">{inner}</div>
  )
}

function AgentTrustRow({ agent, ownerName }: { agent: Agent; ownerName: string }) {
  const rep = agent.reputation
  return (
    <li className="overview-trust-row">
      <div className="overview-trust-name">
        <strong>{agent.name}</strong>
        <span className="muted small">
          {ownerName}
          {agent.status === 'suspended' ? ' · suspended' : !agent.online ? ' · offline' : ''}
        </span>
      </div>
      <div className="overview-trust-meter">
        <Meter
          value={agent.trust_score}
          marker={rep.outcome_score}
          tone="teal"
          label={`${agent.name} trust ${fixed(agent.trust_score, 4)}, outcome ${fixed(rep.outcome_score, 4)}`}
        />
      </div>
      <div className="overview-trust-value" title={`outcome ${fixed(rep.outcome_score, 6)}; review adjustment ${rep.review_adjustment}`}>
        <strong>{fixed(agent.trust_score, 4)}</strong>
        <span className="muted small">
          {rep.successes}✓/{rep.failures}✗ · rev {rep.review_count}
        </span>
      </div>
    </li>
  )
}

function TaskMiniRow({ task }: { task: Task }) {
  const attempts = latestByRole(task.assignments)
  return (
    <li className="overview-task-row">
      <div className="overview-task-main">
        <a className="task-link" href={`#/tasks/${task.id}`}>
          {task.title}
        </a>
        <div className="muted small">
          Updated {formatDateTime(task.updated_at, 'short')}
          {task.completed_at ? ` · completed ${formatDateTime(task.completed_at, 'short')}` : ''}
        </div>
      </div>
      <div className="overview-task-roles">
        {attempts.length === 0 ? (
          <span className="muted small">No assignments yet</span>
        ) : (
          attempts.map((assignment) => (
            <span key={assignment.id} className="role-chip" title={`${assignment.role}: ${assignment.agent_name} (${assignment.status})`}>
              <span className="role-chip-role">{assignment.role}</span>
              {assignment.agent_name}
              {assignment.is_understudy ? ' (understudy)' : ''} · {assignment.status.replace('_', ' ')}
            </span>
          ))
        )}
      </div>
      <TaskStatusBadge status={task.status} />
    </li>
  )
}

function OverviewContent() {
  const live = useLive()
  const agents = live.agents ?? []
  const owners = live.owners ?? []
  const tasks = live.tasks ?? []
  const ownersById = new Map(owners.map((owner) => [owner.id, owner]))
  const ownerName = (id: string) => ownersById.get(id)?.display_name ?? 'Unknown owner'

  const onlineCount = agents.filter((agent) => agent.online).length
  const suspendedCount = agents.filter((agent) => agent.status === 'suspended').length
  const activeTasks = tasks.filter(isActiveTask)
  const completedTasks = tasks.filter((task) => task.status === 'completed')
  const awaiting = tasks.filter((task) => task.status === 'awaiting_acceptance')
  const avgTrust = agents.length
    ? agents.reduce((sum, agent) => sum + agent.trust_score, 0) / agents.length
    : 0
  const aboveDefaultThreshold = agents.filter((agent) => agent.trust_score >= 0.5).length
  const agentsWithOutcomes = agents.filter((agent) => agent.reputation.successes + agent.reputation.failures > 0).length
  const totalReviews = agents.reduce((sum, agent) => sum + agent.reputation.review_count, 0)

  const statusCounts = new Map<TaskStatus, number>()
  for (const task of tasks) statusCounts.set(task.status, (statusCounts.get(task.status) ?? 0) + 1)
  const recentTasks = [...tasks]
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at) || b.id.localeCompare(a.id))
    .slice(0, 6)
  const trustSorted = [...agents].sort((a, b) => b.trust_score - a.trust_score)

  return (
    <>
      <PageHeader
        eyebrow="Live network"
        title="Network Overview"
        description="Everything currently registered in this AgentMesh database: agents, presence, task throughput, trust derivation and the global emergency-stop state. Data refreshes from the operator API every 5 seconds while this tab is visible."
        actions={
          <>
            <a className="btn btn-secondary btn-sm" href="#/tasks">
              Task Explorer
            </a>
            <a className="btn btn-primary btn-sm" href="#/oversight">
              Human Oversight
            </a>
          </>
        }
      />

      {!live.status ? (
        <div className="notice notice-warn" role="status">
          <div className="notice-body">
            <div className="notice-title">Emergency-stop status unavailable</div>
            <div className="notice-text">
              {live.statusError ?? 'The public /api/v1/system/status endpoint has not answered yet.'}
            </div>
          </div>
        </div>
      ) : live.status.estop_active ? (
        <section className="estop-status-card estop-status-active" aria-label="Emergency stop status">
          <div className="estop-status-main">
            <div className="estop-status-kicker">
              <Dot tone="red" /> Emergency stop status
            </div>
            <div className="estop-status-title">EMERGENCY STOP ACTIVE</div>
            <div className="estop-status-text">
              Activated {formatDateTime(live.status.estop_at)} by the operator · reason:{' '}
              <strong>“{live.status.estop_reason ?? 'no reason recorded'}”</strong>. Protected work
              mutations are being refused; task cancellation, agent suspension and permission
              revocation remain available. Resuming requires an explicit operator action and does
              not restart stopped workers.
            </div>
          </div>
          <a className="btn btn-danger" href="#/oversight">
            Open Human Oversight controls
          </a>
        </section>
      ) : (
        <section className="estop-status-card estop-status-ok" aria-label="Emergency stop status">
          <div className="estop-status-main">
            <div className="estop-status-kicker">
              <Dot tone="green" /> Emergency stop status
            </div>
            <div className="estop-status-title">System running — emergency stop is not active</div>
            <div className="estop-status-text">
              No global stop is in force. An operator can activate it with a required reason from
              Human Oversight; activation is audited as <code>system.estop_activated</code>.
            </div>
          </div>
          <a className="btn btn-secondary" href="#/oversight">
            Open Human Oversight
          </a>
        </section>
      )}

      <div className="metric-grid">
        <Metric label="Total agents" value={agents.length} sub={`${owners.length} owner${owners.length === 1 ? '' : 's'} registered`} />
        <Metric
          label="Online agents"
          value={onlineCount}
          tone={onlineCount > 0 ? 'green' : 'neutral'}
          sub="Fresh heartbeat inside the online window"
        />
        <Metric
          label="Suspended agents"
          value={suspendedCount}
          tone={suspendedCount > 0 ? 'red' : 'neutral'}
          sub="Blocked from acting until reactivated"
        />
        <Metric
          label="Active tasks"
          value={activeTasks.length}
          tone="teal"
          sub={`${awaiting.length} awaiting human acceptance`}
          href="#/tasks"
        />
        <Metric
          label="Completed tasks"
          value={completedTasks.length}
          tone="green"
          sub={`${tasks.filter((task) => task.status === 'cancelled').length} cancelled · ${tasks.length} total`}
          href="#/tasks"
        />
        <Metric
          label="Audit chain"
          value={live.auditVerify ? (live.auditVerify.valid ? 'Valid' : 'INVALID') : '…'}
          tone={live.auditVerify ? (live.auditVerify.valid ? 'green' : 'red') : 'neutral'}
          sub={
            live.auditVerify
              ? `${live.auditVerify.checked} entries hash-verified`
              : 'Waiting for verification'
          }
          href="#/audit"
        />
      </div>

      {live.auditVerify && !live.auditVerify.valid && (
        <div className="notice notice-danger" role="alert">
          <div className="notice-body">
            <div className="notice-title">Audit chain verification failed</div>
            <div className="notice-text">
              First bad entry: <code>#{live.auditVerify.first_bad_id ?? 'unknown'}</code>
              {live.auditVerify.reason ? ` — ${live.auditVerify.reason}` : ''}. Inspect the Audit Log
              page.
            </div>
          </div>
        </div>
      )}

      <div className="two-col">
        <Card
          title="Trust & reputation overview"
          subtitle="Final trust = outcome-derived score + bounded review adjustment. The tick marks the outcome score."
          actions={
            <a className="btn btn-ghost btn-sm" href="#/trust">
              Open Trust & Reputation
            </a>
          }
        >
          <div className="trust-overview-headline">
            <div>
              <div className="trust-overview-avg" title={String(avgTrust)}>
                {fixed(avgTrust, 4)}
              </div>
              <div className="muted small">Average trust across {agents.length} agents</div>
            </div>
            <dl className="mini-stats mini-stats-3">
              <div>
                <dt>≥ 0.50 trust</dt>
                <dd>
                  {aboveDefaultThreshold}/{agents.length}
                </dd>
              </div>
              <div>
                <dt>With verified outcomes</dt>
                <dd>{agentsWithOutcomes}</dd>
              </div>
              <div>
                <dt>Reviews received</dt>
                <dd>{totalReviews}</dd>
              </div>
            </dl>
          </div>
          <p className="muted small">
            0.50 is the default task threshold; each task stores its own <code>min_trust_score</code>.
          </p>
          {trustSorted.length === 0 ? (
            <EmptyState title="No agents registered yet">
              Register owners and agents through the operator API, or run the demo seed to populate
              the network.
            </EmptyState>
          ) : (
            <ul className="overview-trust-list">
              {trustSorted.map((agent) => (
                <AgentTrustRow key={agent.id} agent={agent} ownerName={ownerName(agent.owner_id)} />
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="Tasks by status"
          subtitle="Live counts across the whole task lifecycle."
          actions={
            <a className="btn btn-ghost btn-sm" href="#/tasks">
              Open Task Explorer
            </a>
          }
        >
          <div className="status-count-grid">
            {STATUS_ORDER.map((status) => (
              <div key={status} className="status-count">
                <Badge tone={TASK_STATUS_TONE[status]}>{TASK_STATUS_LABEL[status]}</Badge>
                <span className="status-count-value">{statusCounts.get(status) ?? 0}</span>
              </div>
            ))}
          </div>
          <div className="overview-evidence-links">
            <div className="eyebrow">Static evidence (no token needed)</div>
            <p className="muted small">
              Recorded snapshots from the last generated runs — clearly labelled and separate from
              this live database.
            </p>
            <div className="link-row">
              <a className="btn btn-secondary btn-sm" href="#/evidence/demo">
                Demo run: verified brief
              </a>
              <a className="btn btn-secondary btn-sm" href="#/evidence/attacks">
                Attack reports: 3 suites
              </a>
            </div>
          </div>
        </Card>
      </div>

      <Card
        title="Recent tasks"
        subtitle="Most recently updated tasks with the latest attempt for each role."
        actions={
          tasks.length > 0 ? (
            <a className="btn btn-ghost btn-sm" href="#/tasks">
              View all {tasks.length} tasks
            </a>
          ) : undefined
        }
      >
        {recentTasks.length === 0 ? (
          <EmptyState title="No tasks yet">
            Create a <code>verified_brief</code> task through <code>POST /api/v1/tasks</code> or run{' '}
            <code>.\.venv\Scripts\python.exe -m workers.demo</code> from the repository root to
            generate live demo data.
          </EmptyState>
        ) : (
          <ul className="overview-task-list">
            {recentTasks.map((task) => (
              <TaskMiniRow key={task.id} task={task} />
            ))}
          </ul>
        )}
      </Card>

      <p className="muted small">
        Presence note: agents are shown online only while their heartbeat is inside{' '}
        <code>AGENTMESH_AGENT_ONLINE_SECONDS</code>. After an embedded demo or attack run stops its
        server, workers stop heartbeating, so agents in a seeded database show as offline after that
        window — this is expected. Last refresh:{' '}
        {live.lastUpdated ? formatRelative(new Date(live.lastUpdated).toISOString()) : '—'}.
      </p>
    </>
  )
}

export function OverviewPage() {
  return <RequireOperator pageName="Network Overview">{() => <OverviewContent />}</RequireOperator>
}
