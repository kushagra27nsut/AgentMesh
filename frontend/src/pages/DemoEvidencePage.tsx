import { useMemo, useState } from 'react'

import { getDemoEvidence, getEvidenceManifest } from '../api/client'
import {
  ARTIFACT_TYPE_LABEL,
  ROLE_LABEL,
  fixed,
  formatBytes,
  formatDateTime,
  humanizeExclusionReason,
  shortId,
  type Tone,
} from '../api/format'
import type {
  Artifact,
  EvidenceManifest,
  TaskAssignment,
  VerifiedBriefEvidence,
  WorkerEvent,
} from '../api/types'
import { ArtifactCard } from '../components/Artifacts'
import { AuditEntryList } from '../components/AuditEntryView'
import { ReviewList } from '../components/Reviews'
import {
  AssignmentCard,
  PipelineView,
  TaskStatusBadge,
  sortAssignments,
} from '../components/TaskViews'
import { TrustCompact } from '../components/TrustBreakdown'
import {
  Badge,
  Card,
  EmptyState,
  ErrorPanel,
  InlineNotice,
  JsonView,
  KeyValueList,
  LoadingPanel,
  PageHeader,
  StaticEvidenceBanner,
  type KeyValueItem,
} from '../components/ui'
import { useAsyncResource } from '../hooks/useAsyncResource'

interface DemoEvidenceBundle {
  demo: VerifiedBriefEvidence
  manifest: EvidenceManifest
}

function artifactOrder(artifact: Artifact): number {
  const typeOrder: Record<string, number> = { research: 0, synthesis: 1, verification: 2 }
  return typeOrder[artifact.artifact_type] ?? 3
}

function classifyWorkerEvent(event: WorkerEvent): { label: string; tone: Tone } {
  switch (event.event) {
    case 'discovery.completed':
      return { label: 'Discovery', tone: 'blue' }
    case 'work.submitted':
      return {
        label: event.is_understudy ? 'Work accepted (Understudy)' : 'Work accepted',
        tone: event.is_understudy ? 'purple' : 'green',
      }
    case 'work.rejected':
      return { label: 'Work rejected → rematch', tone: 'red' }
    case 'understudy.assignment_received':
      return { label: 'Understudy assigned', tone: 'purple' }
    case 'worker.stopped':
      return { label: 'Worker stopped', tone: 'amber' }
    default:
      return { label: event.event, tone: 'neutral' }
  }
}

function WorkerEventCard({
  event,
  index,
  agentNames,
}: {
  event: WorkerEvent
  index: number
  agentNames: Map<string, string>
}) {
  const kind = classifyWorkerEvent(event)
  const agentId = event.agent_id
  const agentName =
    event.agent ?? (agentId ? agentNames.get(agentId) ?? shortId(agentId) : 'system')

  return (
    <li className={`worker-event worker-event-${kind.tone}`}>
      <div className="worker-event-index" aria-hidden="true">
        {index + 1}
      </div>
      <div className="worker-event-body">
        <div className="worker-event-head">
          <Badge tone={kind.tone} className="badge-strong">
            {kind.label}
          </Badge>
          <span className="mono small muted">{event.event}</span>
          <span className="worker-event-agent">
            {agentName}
            {event.role ? ` · ${ROLE_LABEL[event.role as keyof typeof ROLE_LABEL] ?? event.role}` : ''}
          </span>
        </div>

        {event.event === 'discovery.completed' && (
          <div className="worker-event-detail">
            <div className="small">
              Capability <code>{event.capability}</code> · considered {event.considered ?? '—'} ·
              eligible {event.eligible ?? '—'}
            </div>
            {event.candidates && event.candidates.length > 0 && (
              <div className="small">
                <span className="muted">Eligible candidates: </span>
                {event.candidates
                  .map(
                    (candidate) =>
                      `#${candidate.rank ?? '?'} ${candidate.name} (score ${fixed(candidate.score, 4)}, trust ${fixed(candidate.trust_score, 4)})`,
                  )
                  .join(' · ')}
              </div>
            )}
            {event.excluded && event.excluded.length > 0 && (
              <details className="nested-details">
                <summary>Excluded agents ({event.excluded.length}) with reason codes</summary>
                <ul className="plain-list small">
                  {event.excluded.map((excluded) => (
                    <li key={excluded.agent_id}>
                      <strong>{excluded.name}</strong> —{' '}
                      {excluded.reasons.map(humanizeExclusionReason).join('; ')}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        )}

        {event.event === 'work.submitted' && (
          <div className="worker-event-detail small">
            <div>
              {event.artifact_type ? ARTIFACT_TYPE_LABEL[event.artifact_type as keyof typeof ARTIFACT_TYPE_LABEL] ?? event.artifact_type : 'Artifact'}{' '}
              accepted by <code>{event.validator ?? 'validator'}</code> · task status{' '}
              <code>{event.task_status ?? '—'}</code>
              {event.is_understudy ? ' · submitted by the Understudy replacement' : ''}
            </div>
            <div className="muted">
              artifact <code>{shortId(event.artifact_id, 12)}</code> · sha256{' '}
              <code>{shortId(event.sha256 as string | undefined, 16)}</code>
            </div>
          </div>
        )}

        {event.event === 'work.rejected' && (
          <div className="worker-event-detail small">
            <div>
              <Badge tone="red">REJECTED</Badge> validator <code>{event.validator ?? '—'}</code> ·
              errors: <code>{(event.errors ?? []).join(', ') || '—'}</code>
            </div>
            {event.reason && (
              <div className="muted">
                reason <code>{event.reason}</code>
              </div>
            )}
            {event.rematch?.attempted && (
              <div className="rematch-inline">
                <strong>Automatic rematch:</strong> {event.rematch.summary ?? 'attempted'} ·{' '}
                {event.rematch.assignments.length > 0
                  ? event.rematch.assignments
                      .map(
                        (assignment) =>
                          `${ROLE_LABEL[assignment.role] ?? assignment.role} → ${
                            agentNames.get(assignment.agent_id) ?? shortId(assignment.agent_id)
                          }${assignment.is_understudy ? ' (Understudy, is_understudy=true)' : ''}`,
                      )
                      .join('; ')
                  : 'no assignments'}
                {event.rematch.unfilled_roles.length > 0
                  ? ` · unfilled: ${event.rematch.unfilled_roles.join(', ')}`
                  : ''}
              </div>
            )}
          </div>
        )}

        {event.event === 'understudy.assignment_received' && (
          <div className="worker-event-detail small">
            Understudy replacement received assignment{' '}
            <code>{shortId(typeof event.assignment_id === 'string' ? event.assignment_id : null, 12)}</code>{' '}
            for role <strong>{event.role ?? '—'}</strong> with <code>is_understudy: {String(event.is_understudy)}</code>.
          </div>
        )}

        {!['discovery.completed', 'work.submitted', 'work.rejected', 'understudy.assignment_received'].includes(
          event.event,
        ) && <JsonView value={event} summary="Event payload" />}
      </div>
    </li>
  )
}

function DemoContent({ bundle }: { bundle: DemoEvidenceBundle }) {
  const { demo, manifest } = bundle
  const { task, artifacts, reviews, agents } = demo
  const [showAllAudit, setShowAllAudit] = useState(false)

  const agentNames = useMemo(() => new Map(agents.map((agent) => [agent.id, agent.name])), [agents])
  const checksPassed = demo.provenance_checks.filter((check) => check.passed).length
  const checksTotal = demo.provenance_checks.length
  const acceptedArtifacts = artifacts.filter((artifact) => artifact.status === 'accepted')
  const rejectedArtifacts = artifacts.filter((artifact) => artifact.status === 'rejected')
  const sortedArtifacts = [...artifacts].sort(
    (a, b) => artifactOrder(a) - artifactOrder(b) || a.submitted_at.localeCompare(b.submitted_at),
  )
  const sortedAssignments = sortAssignments(task.assignments)
  const understudyAssignments = sortedAssignments.filter((assignment) => assignment.is_understudy)
  const failedPrimary = sortedAssignments.find(
    (assignment) => assignment.role === 'scribe' && !assignment.is_understudy && assignment.status === 'failed',
  )
  const acceptedSynthesis = sortedArtifacts.find(
    (artifact) => artifact.artifact_type === 'synthesis' && artifact.status === 'accepted',
  )
  const rejectedSynthesis = sortedArtifacts.find(
    (artifact) => artifact.artifact_type === 'synthesis' && artifact.status === 'rejected',
  )
  const understudyTasksByAgent = new Map<string, string[]>()
  for (const assignment of task.assignments) {
    if (!assignment.is_understudy) continue
    const list = understudyTasksByAgent.get(assignment.agent_id) ?? []
    list.push(task.title)
    understudyTasksByAgent.set(assignment.agent_id, list)
  }

  const reviewAuditById = new Map<string, Record<string, unknown>>()
  for (const entry of demo.audit.task_entries) {
    if (entry.action === 'review.created' && typeof entry.data.review_id === 'string') {
      reviewAuditById.set(entry.data.review_id, entry.data)
    }
  }

  const taskItems: KeyValueItem[] = [
    { label: 'Task ID', value: task.id, mono: true, wide: true },
    { label: 'Status at snapshot', value: <TaskStatusBadge status={task.status} /> },
    { label: 'Template', value: task.template, mono: true },
    { label: 'Minimum trust', value: fixed(task.min_trust_score, 2) },
    { label: 'Created', value: formatDateTime(task.created_at) },
    { label: 'Completed', value: formatDateTime(task.completed_at) },
    { label: 'Acceptance reason', value: demo.accept_reason, wide: true },
  ]

  const demoFiles = manifest.groups.demo.files
  const attacksFiles = manifest.groups.attacks.files

  return (
    <>
      <PageHeader
        eyebrow="Static evidence · recorded snapshot"
        title="Demo run: three-agent Verified Brief"
        description="A recorded, reproducible end-to-end run of the verified_brief workflow: Scout research, a primary Scribe synthesis rejected by the deterministic validator, automatic Understudy Scribe rematching and recovery, Auditor verification, human acceptance, two signed reviews and a verified audit chain."
        actions={
          <>
            <a className="btn btn-secondary btn-sm" href="#/evidence/attacks">
              Attack reports (static)
            </a>
            <a className="btn btn-primary btn-sm" href="#/overview">
              Open live console
            </a>
          </>
        }
      />

      <StaticEvidenceBanner source="demo_output/verified_brief.json" generatedAt={formatDateTime(demo.generated_at)}>
        This page renders <code>demo_output/verified_brief.json</code> (run id{' '}
        <code>{demo.demo}</code>), a snapshot generated{' '}
        <strong>{formatDateTime(demo.generated_at)}</strong> in <code>{demo.server.mode}</code> mode.
        It is <strong>not</strong> live API data: it does not read the running database and does not
        change when the mesh changes. Buttons that look like actions on this page only navigate or
        download allowlisted evidence files.
      </StaticEvidenceBanner>

      <div className="metric-grid">
        <div className="metric">
          <div className="metric-label">Provenance checks</div>
          <div className={`metric-value ${checksPassed === checksTotal ? 'metric-green' : 'metric-red'}`}>
            {checksPassed}/{checksTotal}
          </div>
          <div className="metric-sub">Evaluated against the recorded API state</div>
        </div>
        <div className="metric">
          <div className="metric-label">Task</div>
          <div className="metric-value metric-green">Completed</div>
          <div className="metric-sub">Accepted by the operator after Understudy recovery</div>
        </div>
        <div className="metric">
          <div className="metric-label">Artifacts</div>
          <div className="metric-value">{artifacts.length}</div>
          <div className="metric-sub">
            {acceptedArtifacts.length} accepted · {rejectedArtifacts.length} rejected (kept as evidence)
          </div>
        </div>
        <div className="metric">
          <div className="metric-label">Understudy recovery</div>
          <div className="metric-value metric-purple">
            {understudyAssignments.length > 0 ? 'Recorded' : '—'}
          </div>
          <div className="metric-sub">
            {understudyAssignments.map((assignment) => assignment.agent_name).join(', ') || 'no understudy assignment'}
          </div>
        </div>
        <div className="metric">
          <div className="metric-label">Reviews</div>
          <div className="metric-value">{reviews.length}</div>
          <div className="metric-sub">Subjective · weighted · trust adjustment bounded</div>
        </div>
        <div className="metric">
          <div className="metric-label">Audit chain</div>
          <div className={`metric-value ${demo.audit.verify.valid ? 'metric-green' : 'metric-red'}`}>
            {demo.audit.verify.valid ? 'Valid' : 'INVALID'}
          </div>
          <div className="metric-sub">{demo.audit.verify.checked} entries hash-verified</div>
        </div>
      </div>

      {/* ------------------------------------------------------------------ */}
      {/* Story                                                               */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title="What this run demonstrates"
        subtitle="The primary Scribe's artifact is rejected, the Understudy replacement recovers the slot, and the rejected attempt stays visible next to the accepted chain."
      >
        <div className="demo-story-grid">
          <div className="demo-story-step demo-story-reject">
            <Badge tone="red" className="badge-strong">
              Step 1 · Rejected primary Scribe
            </Badge>
            <h3>{failedPrimary?.agent_name ?? 'Primary Scribe'} failed validation</h3>
            {failedPrimary && (
              <>
                <p className="small">
                  Assignment <code>{shortId(failedPrimary.id)}</code> ({ROLE_LABEL[failedPrimary.role]})
                  ended as <code>{failedPrimary.status}</code> with reason{' '}
                  <code>{failedPrimary.status_reason}</code>.
                </p>
                <p className="small">
                  The submitted synthesis omitted one of the three accepted research citations. The
                  deterministic validator <code>synthesis_v1</code> rejected it with{' '}
                  <code>{rejectedSynthesis?.validation.errors.join(', ') || 'citations.coverage'}</code>.
                  The artifact is stored as rejected evidence and the Scribe&apos;s outcome trust drops to{' '}
                  <strong>{fixed(agents.find((agent) => agent.id === failedPrimary.agent_id)?.trust_score ?? null, 4)}</strong>{' '}
                  ({agents.find((agent) => agent.id === failedPrimary.agent_id)?.reputation.successes ?? 0}✓ /{' '}
                  {agents.find((agent) => agent.id === failedPrimary.agent_id)?.reputation.failures ?? 0}✗).
                </p>
              </>
            )}
          </div>
          <div className="demo-story-step demo-story-rematch">
            <Badge tone="purple" className="badge-strong">
              Step 2 · Automatic Understudy rematch
            </Badge>
            <h3>Backend rematched the unfilled Scribe role</h3>
            {understudyAssignments.map((assignment) => (
              <p key={assignment.id} className="small">
                <strong>{assignment.agent_name}</strong> was assigned as the replacement Scribe with{' '}
                <code>is_understudy: true</code> (separate owner and keypair from the primary Scribe).
                Match score {fixed(assignment.match_score, 4)} — the backend&apos;s discovery/ranking
                solver selected it; the demo orchestrator only verified the choice.
              </p>
            ))}
            {rejectedSynthesis && acceptedSynthesis && (
              <p className="small muted">
                Rejected artifact <code>{shortId(rejectedSynthesis.id)}</code> remains immutable; the
                accepted synthesis is a different artifact <code>{shortId(acceptedSynthesis.id)}</code>.
              </p>
            )}
          </div>
          <div className="demo-story-step demo-story-accept">
            <Badge tone="green" className="badge-strong">
              Step 3 · Recovery, verification &amp; acceptance
            </Badge>
            <h3>Understudy synthesis passed; Auditor verified it</h3>
            <p className="small">
              {acceptedSynthesis
                ? `${agentNames.get(acceptedSynthesis.agent_id) ?? 'Understudy'} submitted an accepted synthesis with complete citations and finding coverage, pinning the accepted research SHA-256. `
                : ''}
              The Auditor then submitted an accepted verification artifact pinning the Understudy
              synthesis id and digest. The operator accepted the deliverable (<code>task.accepted</code>),
              moving the task to <code>completed</code> and unlocking post-completion reviews.
            </p>
            <p className="small muted">
              {demo.provenance_checks.find((check) => check.name === 'understudy_recovered')?.detail}
            </p>
          </div>
        </div>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Provenance                                                          */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title={`Provenance checks (${checksPassed}/${checksTotal} passed)`}
        subtitle="Assertions evaluated by the demo orchestrator against real backend responses at generation time. They are recorded results, not re-executed in your browser."
      >
        <ol className="provenance-list">
          {demo.provenance_checks.map((check, index) => (
            <li key={check.name} className={`provenance-item ${check.passed ? 'provenance-pass' : 'provenance-fail'}`}>
              <div className="provenance-head">
                <Badge tone={check.passed ? 'green' : 'red'} className="badge-strong">
                  {check.passed ? 'PASS' : 'FAIL'}
                </Badge>
                <span className="provenance-index">#{index + 1}</span>
                <code className="provenance-name">{check.name}</code>
              </div>
              <p className="provenance-detail">{check.detail}</p>
            </li>
          ))}
        </ol>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Worker events                                                       */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title={`Recorded worker event timeline (${demo.workers.events.length} events)`}
        subtitle="Ordered worker events emitted by the four signed workers over HTTP: discovery, signed submissions, the validator rejection with its automatic rematch, and Understudy hand-off."
      >
        {demo.workers.events.length === 0 ? (
          <EmptyState title="No worker events were recorded in this snapshot" />
        ) : (
          <ol className="worker-event-list">
            {demo.workers.events.map((event, index) => (
              <WorkerEventCard
                key={`${event.event}-${index}`}
                event={event}
                index={index}
                agentNames={agentNames}
              />
            ))}
          </ol>
        )}
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Task + pipeline                                                     */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title="Task at snapshot"
        subtitle="Final recorded state of the verified_brief task."
        actions={
          <a className="btn btn-ghost btn-sm" href={`#/tasks/${task.id}`}>
            Try opening this task in the live Task Explorer
          </a>
        }
      >
        <h3 className="task-title">{task.title}</h3>
        <p className="task-description">{task.description}</p>
        <KeyValueList items={taskItems} />
        <InlineNotice tone="static" title="Using the live link above">
          The link targets your running backend. It only shows this task if the live database is the
          same demo database (for example after seeding a fresh server). A default embedded demo run
          stops its own server and uses a different database, so the live explorer may instead report
          that the task ID is not present — this page&apos;s data remains available here.
        </InlineNotice>
      </Card>

      <Card
        title="Artifact progression"
        subtitle="Research → synthesis → verification. Stage 2 shows both the rejected primary attempt and the accepted Understudy replacement."
      >
        <PipelineView artifacts={sortedArtifacts} agentNames={agentNames} />
      </Card>

      <Card
        title={`Artifacts & validation evidence (${sortedArtifacts.length})`}
        subtitle="Each recorded artifact with acceptance status, deterministic validation checks, validation evidence, submitted content and the full JSON shape returned by the API."
      >
        <div className="artifact-list">
          {sortedArtifacts.map((artifact) => {
            const assignment = task.assignments.find((item) => item.id === artifact.assignment_id)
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
      </Card>

      <Card
        title={`Participants & role assignments (${sortedAssignments.length} assignment rows)`}
        subtitle="Chronological attempts per role. The failed primary Scribe sits immediately before the Understudy Scribe replacement."
      >
        <div className="role-attempt-list">
          {sortedAssignments.map((assignment: TaskAssignment) => (
            <div key={assignment.id} className="role-attempt">
              {assignment.is_understudy && (
                <div className="rematch-connector">
                  <span className="rematch-connector-line" aria-hidden="true" />
                  <Badge tone="purple">Understudy fallback assigned after the primary Scribe failed</Badge>
                </div>
              )}
              <AssignmentCard assignment={assignment} />
            </div>
          ))}
        </div>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Agents                                                              */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title="Agent snapshot at generation time"
        subtitle="Six seeded agents: three workers on the accepted team (plus the Understudy), two discovery decoys, and the final trust derived from verified outcomes and reviews. Presence is as recorded during the run."
      >
        <div className="evidence-agent-grid">
          {agents.map((agent) => {
            const understudyTasks = understudyTasksByAgent.get(agent.id) ?? []
            return (
              <article key={agent.id} className="evidence-agent-card">
                <div className="evidence-agent-head">
                  <h3>{agent.name}</h3>
                  <div className="badge-row">
                    {understudyTasks.length > 0 && <Badge tone="purple">Understudy</Badge>}
                    <Badge tone={agent.online ? 'teal' : 'neutral'}>
                      {agent.online ? 'Online (recorded)' : 'Offline (recorded)'}
                    </Badge>
                    <Badge tone="blue">{agent.capabilities.join(', ')}</Badge>
                  </div>
                </div>
                <TrustCompact trustScore={agent.trust_score} reputation={agent.reputation} />
                <div className="chip-row">
                  <span className="chips-label">Permissions</span>
                  {agent.permissions.map((permission) => (
                    <Badge key={permission} tone="teal">
                      {permission}
                    </Badge>
                  ))}
                </div>
                {understudyTasks.length > 0 && (
                  <p className="muted small">
                    Recorded as an Understudy fallback on: {understudyTasks.join(', ')}.
                  </p>
                )}
                <p className="muted small mono" title={agent.id}>
                  {shortId(agent.id)} · fingerprint {shortId(agent.key_fingerprint, 16)}…
                </p>
              </article>
            )
          })}
        </div>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Reviews                                                             */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title={`Reviews at snapshot (${reviews.length})`}
        subtitle="Both reviews are subjective and task-linked. Effective weights reflect the backend's anti-collusion rules: the cross-owner review carries weight 1.0, while the same-owner review is discounted to 0.25."
      >
        <ReviewList reviews={reviews} auditByReviewId={reviewAuditById} agentNames={agentNames} showTask />
        <details className="nested-details">
          <summary>Trust before and after reviews (recorded)</summary>
          <div className="data-table-wrap">
            <table className="data-table compact-table">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Trust before reviews</th>
                  <th>Trust at snapshot</th>
                  <th>Review adjustment</th>
                  <th>Successes / failures</th>
                  <th>Reviews</th>
                </tr>
              </thead>
              <tbody>
                {agents.map((agent) => {
                  const before = demo.agents_before_reviews.find((item) => item.id === agent.id)
                  return (
                    <tr key={agent.id}>
                      <td>{agent.name}</td>
                      <td>{fixed(before?.trust_score ?? null, 4)}</td>
                      <td>
                        <strong>{fixed(agent.trust_score, 4)}</strong>
                      </td>
                      <td>
                        {agent.reputation.review_adjustment > 0 ? '+' : ''}
                        {fixed(agent.reputation.review_adjustment, 4)}
                      </td>
                      <td>
                        {agent.reputation.successes}✓ / {agent.reputation.failures}✗
                      </td>
                      <td>
                        {agent.reputation.review_count} · weight {fixed(agent.reputation.review_weight, 2)}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </details>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Audit                                                               */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title={`Task audit trail (${demo.audit.task_entries.length} task-scoped entries)`}
        subtitle="Chronological, hash-chained entries recorded for this task, including validator rejection evidence, rematch assignment, trust updates and reviews."
        actions={
          <div className="badge-row">
            <Badge tone={demo.audit.verify.valid ? 'green' : 'red'} className="badge-strong">
              {demo.audit.verify.valid ? 'CHAIN VALID' : 'CHAIN INVALID'}
            </Badge>
            <Badge tone="neutral">{demo.audit.verify.checked} entries checked</Badge>
          </div>
        }
      >
        <div className="link-row">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setShowAllAudit((value) => !value)}
            aria-expanded={showAllAudit}
          >
            {showAllAudit ? 'Collapse task audit entries' : `Expand all ${demo.audit.task_entries.length} task audit entries`}
          </button>
          <a className="btn btn-ghost btn-sm" href="#/audit">
            Open the live Audit Log page
          </a>
        </div>
        {showAllAudit && (
          <AuditEntryList entries={demo.audit.task_entries} agentNames={agentNames} showTaskLink={false} />
        )}
        <details className="nested-details">
          <summary>Recorded verification result &amp; task creation snapshot</summary>
          <JsonView value={demo.audit.verify} summary="audit.verify (recorded)" open maxHeight={160} />
          <JsonView
            value={demo.task_created}
            summary="task_created.json (assignments as created, before any failure)"
            maxHeight={280}
          />
        </details>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Sources                                                             */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title={`Synthetic source corpus (${demo.sources.length} sources)`}
        subtitle="Offline source documents used by the Scout. Every finding, synthesis citation and verification check must preserve these exact quotations."
      >
        <div className="source-grid">
          {demo.sources.map((source, index) => {
            const record = source as Record<string, unknown>
            return (
              <article key={String(record.source_id ?? index)} className="source-card">
                <div className="badge-row">
                  <Badge tone="teal">{String(record.source_id ?? `SRC-${index + 1}`)}</Badge>
                  <span className="muted small">
                    {String(record.publisher ?? '')} ({String(record.year ?? '')})
                  </span>
                </div>
                <h3>{String(record.title ?? 'Untitled source')}</h3>
                <blockquote>“{String(record.exact_quotation ?? '')}”</blockquote>
                <p className="small">
                  <span className="muted">Finding: </span>
                  {String(record.finding ?? '')}
                </p>
                {typeof record.url === 'string' && (
                  <p className="small muted mono">{record.url} (synthetic example URL)</p>
                )}
              </article>
            )
          })}
        </div>
      </Card>

      {/* ------------------------------------------------------------------ */}
      {/* Files                                                               */}
      {/* ------------------------------------------------------------------ */}
      <Card
        title="Evidence files available on this frontend server"
        subtitle="Read-only allowlist served from /evidence/demo/*. Raw JSON and Markdown files can be opened or downloaded for inspection."
      >
        <div className="data-table-wrap">
          <table className="data-table compact-table">
            <thead>
              <tr>
                <th>File</th>
                <th>Status</th>
                <th>Size</th>
                <th>Last modified (frontend file)</th>
                <th>Link</th>
              </tr>
            </thead>
            <tbody>
              {demoFiles.map((file) => (
                <tr key={file.name}>
                  <td>
                    <code>demo_output/{file.name}</code>
                  </td>
                  <td>
                    {file.available ? (
                      <Badge tone="green">available</Badge>
                    ) : (
                      <Badge tone="neutral">not generated</Badge>
                    )}
                  </td>
                  <td>{formatBytes(file.size_bytes)}</td>
                  <td>{file.modified_at ? formatDateTime(file.modified_at) : '—'}</td>
                  <td>
                    {file.available ? (
                      <a href={file.url} target="_blank" rel="noreferrer">
                        open
                      </a>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="muted small">
          Not served by design: <code>demo_output/seed.json</code> (contains synthetic demo private
          keys), SQLite database/WAL/SHM files, <code>sources.json</code> and{' '}
          <code>server.log</code>. Attack evidence files:{' '}
          {attacksFiles.filter((file) => file.available).length}/{attacksFiles.length} available — see
          the <a href="#/evidence/attacks">Attack Reports</a> page. Manifest policy: {manifest.policy}
        </p>
      </Card>

      <p className="muted small">
        Snapshot generated {formatDateTime(demo.generated_at)} · demo id <code>{demo.demo}</code> ·
        recorded server base URL <code>{demo.server.base_url}</code> in <code>{demo.server.mode}</code>{' '}
        mode. To refresh this evidence, re-run the demo generator on a fresh database.
      </p>
    </>
  )
}

export function DemoEvidencePage() {
  const resource = useAsyncResource<DemoEvidenceBundle>(async (signal) => {
    const [demo, manifest] = await Promise.all([
      getDemoEvidence(signal),
      getEvidenceManifest(signal),
    ])
    return { demo, manifest }
  }, [])

  if (resource.data) return <DemoContent bundle={resource.data} />

  return (
    <>
      <PageHeader
        eyebrow="Static evidence · recorded snapshot"
        title="Demo run: three-agent Verified Brief"
        description="Recorded evidence of the reproducible demo run."
      />
      {resource.error ? (
        <ErrorPanel
          title="Demo evidence has not been generated or is unavailable"
          error={resource.error}
          onRetry={resource.reload}
          context={
            <>
              Generate the evidence from the repository root, then reload:{' '}
              <code>.\.venv\Scripts\python.exe -m workers.demo</code>. The live pages (
              <a href="#/overview">Network Overview</a>) do not depend on these files.
            </>
          }
        />
      ) : (
        <LoadingPanel label="Loading recorded demo evidence…" />
      )}
    </>
  )
}
