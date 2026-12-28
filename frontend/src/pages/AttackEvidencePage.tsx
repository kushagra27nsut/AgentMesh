import { useMemo } from 'react'

import { getAttackEvidence, getEvidenceManifest } from '../api/client'
import {
  compactValue,
  fixed,
  formatBytes,
  formatDateTime,
  shortId,
  signed,
} from '../api/format'
import type {
  AttackCase,
  AttackCheck,
  AttackSuite,
  AttacksReport,
  AuditEntryLike,
  EvidenceManifest,
  TrustChange,
} from '../api/types'
import { AuditEntryList } from '../components/AuditEntryView'
import { TrustCompact } from '../components/TrustBreakdown'
import {
  Badge,
  Card,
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

interface AttackEvidenceBundle {
  report: AttacksReport
  manifest: EvidenceManifest
}

interface FakeReviewsFinalState {
  agents?: Record<string, { trust_score?: number }>
  artifacts?: Array<Record<string, unknown>>
  assignments?: Array<Record<string, unknown>>
  reviews?: Array<Record<string, unknown>>
  task_status?: string
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function checksSummary(checks: AttackCheck[] | undefined) {
  const list = checks ?? []
  const passed = list.filter((check) => check.passed).length
  return { passed, total: list.length }
}

// ---------------------------------------------------------------------------
// Generic pieces
// ---------------------------------------------------------------------------

function CheckList({ checks }: { checks: AttackCheck[] }) {
  if (checks.length === 0) return <p className="muted small">No checks recorded for this item.</p>
  return (
    <ul className="check-list">
      {checks.map((check, index) => (
        <li key={`${check.name}-${index}`} className={check.passed ? 'check-pass' : 'check-fail'}>
          <Badge tone={check.passed ? 'green' : 'red'}>{check.passed ? 'PASS' : 'FAIL'}</Badge>
          <code className="check-name">{check.name}</code>
          {check.detail && <span className="check-message">{check.detail}</span>}
        </li>
      ))}
    </ul>
  )
}

function expectedItems(expected: Record<string, unknown> | null | undefined): KeyValueItem[] {
  if (!expected) return []
  return Object.entries(expected).map(([key, value]) => ({
    label: key.replace(/_/g, ' '),
    value: Array.isArray(value) ? value.length > 0 ? value.map((item) => compactValue(item)).join(', ') : 'none' : compactValue(value),
    mono: typeof value === 'number' || typeof value === 'boolean' || Array.isArray(value),
  }))
}

function observedItems(observed: AttackCase['observed_response']): KeyValueItem[] {
  if (!observed) return []
  const items: KeyValueItem[] = []
  if (observed.status !== undefined) {
    items.push({ label: 'HTTP status', value: observed.status, mono: true })
  }
  if (observed.error) {
    items.push({ label: 'error.code', value: observed.error.code ?? '—', mono: true })
    if (observed.error.message) items.push({ label: 'error.message', value: observed.error.message })
    if (observed.error.details !== undefined && observed.error.details !== null) {
      items.push({
        label: 'error.details',
        value: compactValue(observed.error.details),
        mono: true,
        wide: true,
      })
    }
  }
  if (observed.body) {
    const body = observed.body
    if (body.error && typeof body.error === 'object' && !('code' in observed)) {
      const error = body.error as { code?: string; message?: string; details?: unknown }
      items.push({ label: 'error.code', value: error.code ?? '—', mono: true })
      if (error.message) items.push({ label: 'error.message', value: error.message })
      if (error.details) items.push({ label: 'error.details', value: compactValue(error.details), mono: true })
    }
    const bodyFields: Array<[string, string]> = [
      ['review_id', 'review id'],
      ['id', 'id'],
      ['reviewer_name', 'reviewer'],
      ['reviewee_name', 'reviewee'],
      ['rating', 'rating'],
      ['weight', 'weight'],
      ['created_at', 'created at'],
      ['accepted', 'accepted'],
      ['artifact_status', 'artifact status'],
      ['artifact_id', 'artifact id'],
      ['assignment_status', 'assignment status'],
      ['rejection_reason', 'rejection reason'],
      ['task_status', 'task status'],
      ['rejected_by', 'rejected by'],
    ]
    for (const [key, label] of bodyFields) {
      if (body[key] !== undefined && body[key] !== null) {
        items.push({ label, value: compactValue(body[key]), mono: key !== 'reviewer_name' && key !== 'reviewee_name' })
      }
    }
    const validation = asRecord(body.validation)
    if (validation) {
      items.push({
        label: 'validation',
        value: `valid=${String(validation.valid)} · errors=${compactValue(validation.errors)}`,
        mono: true,
        wide: true,
      })
    }
    const rematch = asRecord(body.rematch)
    if (rematch) {
      const assignments = Array.isArray(rematch.assignments) ? rematch.assignments : []
      items.push({
        label: 'rematch',
        value:
          `attempted=${String(rematch.attempted)} · ${compactValue(rematch.summary)} · ` +
          assignments
            .map((raw) => {
              const a = asRecord(raw)
              if (!a) return compactValue(raw)
              return `${compactValue(a.role)} → ${shortId(String(a.agent_id ?? ''))}${
                a.is_understudy ? ' (understudy)' : ''
              }`
            })
            .join('; '),
        wide: true,
      })
    }
    if (body.comment !== undefined) items.push({ label: 'comment', value: compactValue(body.comment), wide: true })
  }
  return items
}

function expectedSummaryText(expected: Record<string, unknown> | null | undefined): string {
  if (!expected) return 'Permitted action — no rejection expected; review/trust limits still apply.'
  const status = expected.http_status !== undefined ? `HTTP ${compactValue(expected.http_status)}` : null
  const code = expected.error_code !== undefined ? compactValue(expected.error_code) : null
  const parts = [status, code].filter(Boolean)
  return parts.length > 0 ? parts.join(' · ') : 'See expected conditions'
}

function observedSummaryText(observed: AttackCase['observed_response']): string {
  if (!observed) return 'No response recorded'
  const status = observed.status !== undefined ? `HTTP ${observed.status}` : null
  const code = observed.error?.code ?? null
  const parts = [status, code].filter(Boolean)
  if (parts.length > 0) return parts.join(' · ')
  if (observed.body) return 'Permitted response body'
  return 'See raw response'
}

function AttackCaseCard({
  attack,
  agentNames,
}: {
  attack: AttackCase
  agentNames: Map<string, string>
}) {
  const auditActions = attack.audit?.actions ?? attack.audit_actions ?? []
  const auditEntries = attack.audit?.entries ?? []
  const request = attack.request ?? null
  const stateChanged =
    attack.state_changed === true
      ? { label: 'State changed: yes', tone: 'amber' as const }
      : attack.state_changed === false
        ? { label: 'State unchanged', tone: 'green' as const }
        : null

  return (
    <article className={`attack-case ${attack.passed ? 'attack-case-pass' : 'attack-case-fail'}`}>
      <header className="attack-case-head">
        <div className="attack-case-title-row">
          <Badge tone={attack.passed ? 'green' : 'red'} className="badge-strong">
            {attack.passed ? 'PASS' : 'FAIL'}
          </Badge>
          <h3>{attack.title}</h3>
        </div>
        <div className="badge-row">
          <code className="attack-case-id">{attack.id}</code>
          {stateChanged && <Badge tone={stateChanged.tone}>{stateChanged.label}</Badge>}
          {attack.weight !== undefined && <Badge tone="purple">weight {fixed(attack.weight, 2)}</Badge>}
          {attack.review_id && <Badge tone="blue">review {shortId(String(attack.review_id))}</Badge>}
        </div>
      </header>

      {attack.description && <p className="attack-case-description">{attack.description}</p>}

      <div className="attack-compare">
        <div className="attack-compare-col attack-compare-expected">
          <div className="attack-compare-label">Expected</div>
          <div className="attack-compare-headline">{expectedSummaryText(attack.expected)}</div>
          {attack.expected && <KeyValueList items={expectedItems(attack.expected)} />}
        </div>
        <div className="attack-compare-arrow" aria-hidden="true">
          →
        </div>
        <div className="attack-compare-col attack-compare-observed">
          <div className="attack-compare-label">Observed</div>
          <div className="attack-compare-headline">{observedSummaryText(attack.observed_response)}</div>
          <KeyValueList items={observedItems(attack.observed_response)} />
        </div>
      </div>

      <div className="attack-audit-row">
        <span className="muted small">Audit entries written by this attempt:</span>
        {auditActions.length === 0 ? (
          <Badge tone="neutral">none</Badge>
        ) : (
          auditActions.map((action, index) => (
            <Badge key={`${action}-${index}`} tone={action === 'review.created' || action === 'trust.updated' ? 'blue' : 'amber'} className="mono">
              {action}
            </Badge>
          ))
        )}
      </div>

      <details className="nested-details">
        <summary>
          Case checks ({attack.checks?.length ?? 0}), raw request, expected/observed JSON and audit entries
          {attack.checks && attack.checks.some((check) => !check.passed) ? ' — includes failures' : ''}
        </summary>
        <div className="attack-case-details">
          {attack.checks && attack.checks.length > 0 && <CheckList checks={attack.checks} />}
          <div className="attack-json-grid">
            <JsonView value={request} summary="Request (method, path, payload)" maxHeight={260} />
            <JsonView value={attack.expected} summary="Expected" maxHeight={200} />
            <JsonView value={attack.observed_response} summary="Observed response" maxHeight={260} />
          </div>
          {auditEntries.length > 0 && (
            <div>
              <h4 className="attack-subtitle">Audit entries appended ({auditEntries.length})</h4>
              <AuditEntryList entries={auditEntries as AuditEntryLike[]} agentNames={agentNames} showTaskLink={false} />
            </div>
          )}
        </div>
      </details>
    </article>
  )
}

// ---------------------------------------------------------------------------
// Suite-specific sections
// ---------------------------------------------------------------------------

function TrustChangesTable({
  changes,
  agentNames,
}: {
  changes: TrustChange[]
  agentNames: Map<string, string>
}) {
  if (changes.length === 0) return null
  return (
    <div className="data-table-wrap">
      <table className="data-table compact-table">
        <thead>
          <tr>
            <th>Case</th>
            <th>Agent</th>
            <th>Trust before</th>
            <th>Trust after</th>
            <th>Δ</th>
            <th>Case weight</th>
            <th>After: outcome → final (adjustment)</th>
          </tr>
        </thead>
        <tbody>
          {changes.map((change, index) => {
            const rep = change.after_reputation
            return (
              <tr key={`${change.case_id}-${change.agent_id}-${index}`}>
                <td>
                  <code>{change.case_id}</code>
                </td>
                <td>{agentNames.get(change.agent_id) ?? shortId(change.agent_id)}</td>
                <td>{fixed(change.before_trust, 6)}</td>
                <td>
                  <strong>{fixed(change.after_trust, 6)}</strong>
                </td>
                <td className={change.after_trust >= change.before_trust ? 'text-green' : 'text-amber'}>
                  {signed(change.after_trust - change.before_trust, 6)}
                </td>
                <td>{fixed(change.case_weight ?? null, 2)}</td>
                <td>
                  {rep ? (
                    <>
                      {fixed(rep.outcome_score, 6)} → {fixed(rep.review_adjustment, 6)} adjustment · weight{' '}
                      {fixed(rep.review_weight, 2)} · confidence {fixed(rep.review_confidence, 2)}
                    </>
                  ) : (
                    '—'
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function SuiteSetupDetails({ suite, agentNames }: { suite: AttackSuite; agentNames: Map<string, string> }) {
  const setup = suite.setup
  if (!setup) return null
  const agents = setup.agents ?? []
  const items: KeyValueItem[] = []
  if (setup.task_title) items.push({ label: 'Task', value: String(setup.task_title) })
  if (setup.task_id) items.push({ label: 'Task ID', value: String(setup.task_id), mono: true })
  if (setup.task_status) items.push({ label: 'Initial task status', value: compactValue(setup.task_status), mono: true })
  if (setup.task_status_final) items.push({ label: 'Final task status', value: compactValue(setup.task_status_final), mono: true })
  if (setup.initial_trust) {
    const trustEntries = Object.entries(asRecord(setup.initial_trust) ?? {})
    items.push({
      label: 'Bootstrap / initial trust',
      value: trustEntries
        .map(([slug, value]) => `${slug} ${fixed(Number(value), 2)}`)
        .join(' · '),
    })
  }
  const owners = asRecord(setup.owners)
  if (owners && Object.keys(owners).length > 0) {
    items.push({ label: 'Owners', value: `${Object.keys(owners).length} synthetic owners`, wide: true })
  }
  if (setup.task_status_before_acceptance) {
    items.push({
      label: 'Status before human acceptance',
      value: compactValue(setup.task_status_before_acceptance),
      mono: true,
    })
  }
  if (items.length === 0 && agents.length === 0) return null
  return (
    <details className="nested-details">
      <summary>Synthetic fixtures used by this suite ({agents.length} agents)</summary>
      {items.length > 0 && <KeyValueList items={items} />}
      {agents.length > 0 && (
        <div className="data-table-wrap">
          <table className="data-table compact-table">
            <thead>
              <tr>
                <th>Slug</th>
                <th>Agent</th>
                <th>Capabilities</th>
                <th>Bootstrap trust</th>
                <th>Permissions</th>
                <th>Owner</th>
              </tr>
            </thead>
            <tbody>
              {agents.map((agent) => (
                <tr key={agent.agent_id}>
                  <td>
                    <code>{agent.slug}</code>
                  </td>
                  <td>
                    {agent.name}{' '}
                    <span className="muted small mono" title={agent.agent_id}>
                      {shortId(agent.agent_id)}
                    </span>
                  </td>
                  <td>{agent.capabilities?.join(', ') ?? '—'}</td>
                  <td>{fixed(agent.bootstrap_trust_score ?? null, 2)}</td>
                  <td className="small">
                    {Array.isArray(agent.permissions) ? agent.permissions.map(String).join(', ') : '—'}
                  </td>
                  <td>
                    <span className="mono small" title={agent.owner_id}>
                      {shortId(agent.owner_id)}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small">
        Names above resolved from fixtures{agentNames.size > 0 ? ` (${agentNames.size} identities)` : ''}.
      </p>
    </details>
  )
}

function FakeReviewsExtras({ suite, agentNames }: { suite: AttackSuite; agentNames: Map<string, string> }) {
  const finalTrust = suite.final_trust ?? {}
  const finalAgents = Object.entries(finalTrust)
  const finalState = (suite.state_evidence?.final ?? null) as FakeReviewsFinalState | null
  const reviews = finalState?.reviews ?? []
  const auditEvidence = suite.audit_evidence

  return (
    <>
      <div className="attack-extra-grid">
        <div className="attack-extra-card">
          <h4>Bounded trust after all permitted reviews</h4>
          <p className="muted small">
            Rejected attempts change nothing. The permitted reviews move trust only within the ±0.25
            bounded adjustment, and every move is recorded below.
          </p>
          <div className="final-trust-grid">
            {finalAgents.map(([slug, agent]) => (
              <div key={slug} className="final-trust-card">
                <div className="final-trust-name">
                  <strong>{agent.name}</strong> <code className="small">{slug}</code>
                </div>
                <TrustCompact trustScore={agent.trust_score} reputation={agent.reputation} />
              </div>
            ))}
          </div>
        </div>
        <div className="attack-extra-card">
          <h4>Recorded audit actions after task completion</h4>
          <p className="muted small">
            Exact post-completion counts asserted by the suite (no unexpected mutations):
          </p>
          <div className="badge-row">
            {Object.entries(auditEvidence?.post_completion_actions ?? {}).map(([action, count]) => (
              <Badge
                key={action}
                tone={action === 'review.rejected' || action === 'auth.permission_denied' ? 'amber' : 'blue'}
                className="mono"
              >
                {action} × {count}
              </Badge>
            ))}
          </div>
          <p className="muted small">
            Final reviews stored in state: <strong>{reviews.length}</strong> · review weights:{' '}
            <strong>{reviews.map((review) => fixed(Number(review.weight), 2)).join(', ') || '—'}</strong>.
          </p>
        </div>
      </div>

      {suite.trust_changes && suite.trust_changes.length > 0 && (
        <div className="attack-block">
          <h4 className="attack-subtitle">Trust movement caused by each permitted review</h4>
          <TrustChangesTable changes={suite.trust_changes} agentNames={agentNames} />
        </div>
      )}

      {reviews.length > 0 && (
        <div className="attack-block">
          <h4 className="attack-subtitle">Final stored reviews and effective anti-collusion weights ({reviews.length})</h4>
          <div className="data-table-wrap">
            <table className="data-table compact-table">
              <thead>
                <tr>
                  <th>Review</th>
                  <th>Reviewer</th>
                  <th>Reviewee</th>
                  <th>Rating</th>
                  <th>Effective weight</th>
                </tr>
              </thead>
              <tbody>
                {reviews.map((raw, index) => {
                  const review = asRecord(raw) ?? {}
                  const reviewerId = String(review.reviewer_agent_id ?? '')
                  const revieweeId = String(review.reviewee_agent_id ?? '')
                  return (
                    <tr key={String(review.review_id ?? index)}>
                      <td>
                        <code title={String(review.review_id ?? '')}>{shortId(String(review.review_id ?? ''), 12)}</code>
                      </td>
                      <td>{agentNames.get(reviewerId) ?? shortId(reviewerId)}</td>
                      <td>{agentNames.get(revieweeId) ?? shortId(revieweeId)}</td>
                      <td>{compactValue(review.rating)}/5</td>
                      <td>
                        <Badge tone={Number(review.weight) < 1 ? 'amber' : 'purple'}>
                          {fixed(Number(review.weight), 2)}
                        </Badge>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {finalState?.agents && (
        <p className="muted small">
          Final task status <code>{finalState.task_status ?? '—'}</code> ·{' '}
          {Object.keys(finalState.agents).length} agent snapshots ·{' '}
          {finalState.artifacts?.length ?? 0} artifacts · {finalState.assignments?.length ?? 0} assignments.
        </p>
      )}
    </>
  )
}

function BadWorkExtras({ suite, agentNames }: { suite: AttackSuite; agentNames: Map<string, string> }) {
  const recovery = suite.recovery
  const stateEvidence = suite.state_evidence
  const finalAgents = Object.entries(stateEvidence?.final_agents ?? {})
  const finalArtifacts = stateEvidence?.final_artifacts ?? []
  const setupAgents = suite.setup?.agents ?? []
  const slugNames = new Map(setupAgents.map((agent) => [agent.slug, agent.name]))
  const initialState = suite.setup?.initial_trust ?? {}
  const recoveryEvents = recovery?.worker_events ?? {}

  const finalAssignments = (recovery?.state_final?.assignments ?? []) as Array<Record<string, unknown>>
  const midStatus = recovery?.state_mid_recovery?.task_status
  const finalStatus = recovery?.state_final?.task_status

  return (
    <>
      <div className="attack-extra-grid">
        <div className="attack-extra-card">
          <h4>Rejection → rematch → Understudy recovery</h4>
          <KeyValueList
            items={[
              { label: 'Task status after rejection', value: String(suite.setup?.task_status_after_research ?? 'in_progress') },
              { label: 'Mid-recovery task status', value: String(midStatus ?? '—'), mono: true },
              { label: 'Final task status', value: String(finalStatus ?? '—'), mono: true },
              {
                label: 'Primary Scribe owner',
                value: shortId(recovery?.primary_owner_id ?? '', 12),
                mono: true,
              },
              {
                label: 'Understudy owner (separate)',
                value: shortId(recovery?.understudy_owner_id ?? '', 12),
                mono: true,
              },
              {
                label: 'Understudy agent',
                value: agentNames.get(recovery?.understudy_agent_id ?? '') ?? shortId(recovery?.understudy_agent_id ?? ''),
              },
              {
                label: 'Primary vs Understudy keys differ',
                value:
                  recovery?.primary_key_fingerprint && recovery?.understudy_key_fingerprint
                    ? String(recovery.primary_key_fingerprint !== recovery.understudy_key_fingerprint)
                    : '—',
              },
              {
                label: 'Accepted Understudy synthesis',
                value: shortId(recovery?.accepted_synthesis_artifact_id ?? '', 12),
                mono: true,
              },
              {
                label: 'Accepted verification',
                value: shortId(recovery?.accepted_verification_artifact_id ?? '', 12),
                mono: true,
              },
            ]}
          />
        </div>
        <div className="attack-extra-card">
          <h4>Trust after the bad-work rejection and recovery</h4>
          <p className="muted small">
            Primary Scribe&apos;s rejected synthesis counts as a verified failure (outcome trust drops);
            the Understudy, Scout and Auditor each earn a verified success. No reviews were created in
            this suite, so review adjustment is zero everywhere.
          </p>
          <div className="data-table-wrap">
            <table className="data-table compact-table">
              <thead>
                <tr>
                  <th>Role / slug</th>
                  <th>Agent</th>
                  <th>Initial bootstrap</th>
                  <th>Final trust</th>
                  <th>Outcomes</th>
                  <th>Review adj.</th>
                </tr>
              </thead>
              <tbody>
                {finalAgents.map(([slug, state]) => (
                  <tr key={slug}>
                    <td>
                      <code>{slug}</code>
                    </td>
                    <td>{slugNames.get(slug) ?? agentNames.get(state.agent_id) ?? shortId(state.agent_id)}</td>
                    <td>{fixed(initialState[slug] ?? state.bootstrap_trust_score ?? null, 4)}</td>
                    <td>
                      <strong>{fixed(state.trust_score, 6)}</strong>
                    </td>
                    <td>
                      {state.reputation ? `${state.reputation.successes}✓ / ${state.reputation.failures}✗ (outcome ${fixed(state.reputation.outcome_score, 4)})` : '—'}
                    </td>
                    <td>{state.reputation ? fixed(state.reputation.review_adjustment, 4) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="attack-block">
        <h4 className="attack-subtitle">Final artifacts on the recovered task ({finalArtifacts.length})</h4>
        <div className="data-table-wrap">
          <table className="data-table compact-table">
            <thead>
              <tr>
                <th>Artifact</th>
                <th>Type</th>
                <th>Status</th>
                <th>Validator</th>
                <th>Rejected by / reason</th>
                <th>Hash</th>
                <th>Agent</th>
              </tr>
            </thead>
            <tbody>
              {finalArtifacts.map((raw, index) => {
                const artifact = asRecord(raw) ?? {}
                const validation = asRecord(artifact.validation) ?? {}
                const status = String(artifact.status ?? '')
                const agentId = String(artifact.agent_id ?? '')
                const errors = Array.isArray(validation.errors) ? validation.errors.map(String) : []
                return (
                  <tr key={String(artifact.artifact_id ?? `artifact-row-${index}`)}>
                    <td>
                      <code title={String(artifact.artifact_id ?? '')}>{shortId(String(artifact.artifact_id ?? ''), 12)}</code>
                    </td>
                    <td>{compactValue(artifact.artifact_type)}</td>
                    <td>
                      <Badge tone={status === 'accepted' ? 'green' : 'red'}>{status.toUpperCase()}</Badge>
                    </td>
                    <td>
                      <code>{compactValue(validation.validator)}</code>
                    </td>
                    <td className="small">
                      {artifact.rejected_by ? (
                        <>
                          <Badge tone="red">rejected_by {compactValue(artifact.rejected_by)}</Badge>{' '}
                          <code>{compactValue(artifact.rejection_reason)}</code>
                          {errors.length > 0 && <> · errors {errors.join(', ')}</>}
                        </>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td>
                      <Badge tone={artifact.hash_valid ? 'green' : 'red'}>
                        {artifact.hash_valid ? 'hash valid' : 'hash mismatch'}
                      </Badge>
                    </td>
                    <td>{agentNames.get(agentId) ?? slugNames.get(agentId) ?? shortId(agentId)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      {finalAssignments.length > 0 && (
        <details className="nested-details">
          <summary>Recovery state snapshots (final assignments, mid-recovery and final state)</summary>
          <div className="data-table-wrap">
            <table className="data-table compact-table">
              <thead>
                <tr>
                  <th>Role</th>
                  <th>Agent</th>
                  <th>Understudy</th>
                  <th>Final assignment status</th>
                </tr>
              </thead>
              <tbody>
                {finalAssignments.map((assignment, index) => {
                  const agentId = String(assignment.agent_id ?? '')
                  const role = String(assignment.role ?? '')
                  return (
                    <tr key={String(assignment.assignment_id ?? index)}>
                      <td>{role}</td>
                      <td>{agentNames.get(agentId) ?? shortId(agentId)}</td>
                      <td>{assignment.is_understudy ? <Badge tone="purple">yes</Badge> : 'no'}</td>
                      <td>
                        <Badge
                          tone={
                            assignment.status === 'completed'
                              ? 'green'
                              : assignment.status === 'failed'
                                ? 'red'
                                : 'neutral'
                          }
                        >
                          {compactValue(assignment.status)}
                        </Badge>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <JsonView value={recovery?.state_mid_recovery} summary="state_mid_recovery (task awaiting_acceptance)" maxHeight={240} />
          <JsonView value={recovery?.state_final} summary="state_final (task completed)" maxHeight={240} />
        </details>
      )}

      {Object.keys(recoveryEvents).length > 0 && (
        <div className="attack-block">
          <h4 className="attack-subtitle">Recovery workers: {Object.keys(recoveryEvents).join(', ')}</h4>
          <div className="attack-extra-grid">
            {Object.entries(recoveryEvents).map(([worker, events]) => (
              <div key={worker} className="attack-extra-card">
                <div className="attack-worker-head">
                  <strong>{worker}</strong>
                  <span className="muted small">{events.length} events</span>
                </div>
                <ol className="worker-event-mini">
                  {events.map((event, index) => (
                    <li key={index}>
                      <Badge
                        tone={
                          event.event === 'work.submitted'
                            ? 'green'
                            : event.event === 'understudy.assignment_received'
                              ? 'purple'
                              : 'blue'
                        }
                      >
                        {event.event}
                      </Badge>{' '}
                      <span className="small">
                        {event.agent ?? '—'}
                        {event.capability ? ` · capability ${event.capability}` : ''}
                        {event.is_understudy ? ' · is_understudy=true' : ''}
                        {event.event === 'discovery.completed'
                          ? ` · eligible ${String(event.eligible ?? '—')} of ${String(event.considered ?? '—')}`
                          : ''}
                        {event.validator ? ` · validator ${event.validator}` : ''}
                      </span>
                    </li>
                  ))}
                </ol>
              </div>
            ))}
          </div>
        </div>
      )}

      {suite.audit_evidence?.task_audit_entries && suite.audit_evidence.task_audit_entries.length > 0 && (
        <details className="nested-details">
          <summary>
            Task-scoped audit trail recorded during the attack and recovery (
            {suite.audit_evidence.task_audit_entries.length} entries) · action counts:{' '}
            {Object.entries(suite.audit_evidence.task_audit_actions ?? {})
              .map(([action, count]) => `${action} × ${count}`)
              .join(', ')}
          </summary>
          <AuditEntryList
            entries={suite.audit_evidence.task_audit_entries}
            agentNames={agentNames}
            showTaskLink={false}
          />
        </details>
      )}
    </>
  )
}

// ---------------------------------------------------------------------------
// Suite card
// ---------------------------------------------------------------------------

function SuiteCard({ suite, agentNames }: { suite: AttackSuite; agentNames: Map<string, string> }) {
  const cases = suite.attacks ?? (suite.attack ? [suite.attack] : [])
  const caseSummary = checksSummary(cases.map((item) => ({ name: item.id, passed: item.passed })))
  const checkSummary = checksSummary(suite.checks)
  const auditVerify = suite.audit_evidence?.verify

  return (
    <Card
      id={`suite-${suite.id}`}
      className={`attack-suite ${suite.passed ? 'attack-suite-pass' : 'attack-suite-fail'}`}
      title={
        <span className="attack-suite-title">
          {suite.title}
          <code className="attack-suite-id">{suite.id}</code>
        </span>
      }
      subtitle={suite.description}
      actions={
        <div className="badge-row">
          <Badge tone={suite.passed ? 'green' : 'red'} className="badge-strong badge-lg">
            {suite.passed ? 'SUITE PASS' : 'SUITE FAIL'}
          </Badge>
          {suite.execution_order !== undefined && <Badge tone="neutral">order #{suite.execution_order}</Badge>}
        </div>
      }
    >
      <div className="attack-suite-stats">
        <div className="attack-stat">
          <span className="attack-stat-value">
            {caseSummary.passed}/{caseSummary.total}
          </span>
          <span className="attack-stat-label">cases passed</span>
        </div>
        <div className="attack-stat">
          <span className="attack-stat-value">
            {checkSummary.passed}/{checkSummary.total}
          </span>
          <span className="attack-stat-label">suite checks passed</span>
        </div>
        <div className="attack-stat">
          <span className="attack-stat-value">{auditVerify ? (auditVerify.valid ? 'Valid' : 'INVALID') : '—'}</span>
          <span className="attack-stat-label">
            audit chain{auditVerify ? ` (${auditVerify.checked} entries)` : ''}
          </span>
        </div>
        {suite.audit_evidence?.actions && (
          <div className="attack-stat attack-stat-wide">
            <span className="attack-stat-actions">
              {Object.entries(suite.audit_evidence.actions).map(([action, count]) => (
                <Badge key={action} tone="neutral" className="mono">
                  {action} × {count}
                </Badge>
              ))}
            </span>
            <span className="attack-stat-label">audit actions proven by this suite</span>
          </div>
        )}
      </div>

      <div className="attack-block">
        <h4 className="attack-subtitle">Suite-level PASS/FAIL checks ({checkSummary.passed}/{checkSummary.total})</h4>
        <CheckList checks={suite.checks} />
      </div>

      {suite.id === 'fake_reviews' && <FakeReviewsExtras suite={suite} agentNames={agentNames} />}
      {suite.id === 'bad_work' && <BadWorkExtras suite={suite} agentNames={agentNames} />}

      <div className="attack-block">
        <h4 className="attack-subtitle">
          {cases.length === 1 ? 'Attack case' : `Attack cases (${cases.length})`}
        </h4>
        <div className="attack-case-list">
          {cases.map((attack) => (
            <AttackCaseCard key={attack.id} attack={attack} agentNames={agentNames} />
          ))}
        </div>
      </div>

      <SuiteSetupDetails suite={suite} agentNames={agentNames} />
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function scrollToSuite(suiteId: string) {
  const element = document.getElementById(`suite-${suiteId}`)
  if (element) {
    element.scrollIntoView({ behavior: 'auto', block: 'start' })
    element.focus({ preventScroll: true })
  }
}

function AttackContent({ bundle }: { bundle: AttackEvidenceBundle }) {
  const { report, manifest } = bundle
  const summary = report.summary
  const orderedSuites = useMemo(() => {
    const order = report.suite_order ?? []
    return [...report.suites].sort((a, b) => {
      const delta = order.indexOf(a.id) - order.indexOf(b.id)
      return delta !== 0 ? delta : (a.execution_order ?? 0) - (b.execution_order ?? 0)
    })
  }, [report.suite_order, report.suites])

  const agentNames = useMemo(() => {
    const map = new Map<string, string>()
    for (const suite of report.suites) {
      for (const agent of suite.setup?.agents ?? []) {
        map.set(agent.agent_id, agent.name)
        if (!map.has(agent.slug)) map.set(agent.slug, agent.name)
      }
      for (const agent of Object.values(suite.state_evidence?.final_agents ?? {})) {
        map.set(agent.agent_id, map.get(agent.agent_id) ?? agent.name ?? agent.slug)
      }
      for (const [slug, agent] of Object.entries(suite.final_trust ?? {})) {
        map.set(agent.id, agent.name)
        map.set(slug, agent.name)
      }
    }
    return map
  }, [report.suites])

  const attackFiles = manifest.groups.attacks.files
  const totalCases = report.suites.reduce(
    (sum, suite) => sum + (suite.attacks?.length ?? (suite.attack ? 1 : 0)),
    0,
  )

  return (
    <>
      <PageHeader
        eyebrow="Static evidence · recorded snapshot"
        title="M6 attack reports: impersonation, fake reviews, bad work"
        description="Recorded PASS/FAIL evidence from the HTTP-only red-team harness. Each suite drives the real public API with real Ed25519-signed requests and synthetic fixtures, then asserts explicit checks over responses, business state, audit entries and audit-chain validity."
        actions={
          <>
            <a className="btn btn-secondary btn-sm" href="#/evidence/demo">
              Demo run evidence
            </a>
            <a className="btn btn-primary btn-sm" href="#/overview">
              Open live console
            </a>
          </>
        }
      />

      <StaticEvidenceBanner source="attack_output/attacks_report.json" generatedAt={formatDateTime(report.generated_at)}>
        This page renders <code>attack_output/attacks_report.json</code>, generated{' '}
        <strong>{formatDateTime(report.generated_at)}</strong>
        {report.server?.mode ? (
          <>
            {' '}
            in <code>{report.server.mode}</code> mode
          </>
        ) : null}
        . It is <strong>not</strong> live data: the attack harness stops its own database and server
        after recording these results, and nothing on this page calls <code>/api</code> or changes
        the running mesh.
      </StaticEvidenceBanner>

      <div className="metric-grid">
        <div className="metric">
          <div className="metric-label">Overall result</div>
          <div className={`metric-value ${summary.passed ? 'metric-green' : 'metric-red'}`}>
            {summary.passed ? 'PASS' : 'FAIL'}
          </div>
          <div className="metric-sub">
            {summary.failed_checks.length === 0
              ? 'No failed checks in the recorded report'
              : `${summary.failed_checks.length} failed check${summary.failed_checks.length === 1 ? '' : 's'}`}
          </div>
        </div>
        <div className="metric">
          <div className="metric-label">Suites passed</div>
          <div className={`metric-value ${summary.suites_passed === summary.suites_total ? 'metric-green' : 'metric-red'}`}>
            {summary.suites_passed}/{summary.suites_total}
          </div>
          <div className="metric-sub">impersonation · fake_reviews · bad_work</div>
        </div>
        <div className="metric">
          <div className="metric-label">Attack / review cases</div>
          <div className={`metric-value ${summary.cases_passed === summary.cases_total ? 'metric-green' : 'metric-red'}`}>
            {summary.cases_passed}/{summary.cases_total}
          </div>
          <div className="metric-sub">{totalCases} cases rendered on this page</div>
        </div>
        <div className="metric">
          <div className="metric-label">Suite-level checks</div>
          <div className={`metric-value ${summary.suite_checks_passed === summary.suite_checks_total ? 'metric-green' : 'metric-red'}`}>
            {summary.suite_checks_passed}/{summary.suite_checks_total}
          </div>
          <div className="metric-sub">Assertions over state, audit and trust</div>
        </div>
        <div className="metric">
          <div className="metric-label">Final audit chain</div>
          <div className={`metric-value ${report.final_audit_verify.valid ? 'metric-green' : 'metric-red'}`}>
            {report.final_audit_verify.valid ? 'Valid' : 'INVALID'}
          </div>
          <div className="metric-sub">{report.final_audit_verify.checked} entries hash-verified</div>
        </div>
        <div className="metric">
          <div className="metric-label">Known limitations</div>
          <div className="metric-value">{report.known_limitations.length}</div>
          <div className="metric-sub">Documented explicitly below</div>
        </div>
      </div>

      {!summary.passed && (
        <InlineNotice tone="danger" title="The recorded attack report is not fully passing">
          <ul className="plain-list small">
            {summary.failed_checks.map((check, index) => (
              <li key={index}>{check}</li>
            ))}
          </ul>
        </InlineNotice>
      )}

      <Card
        title="How to read this report"
        subtitle="Each suite runs against a fresh database and seeds its own synthetic owners, agents and task. The recorded evidence is the harness's own PASS/FAIL assertions plus the API responses, state snapshots and audit entries that back them."
      >
        <div className="attack-guide-grid">
          <div>
            <h4>Three suites, fixed order</h4>
            <div className="link-row">
              {orderedSuites.map((suite) => (
                <button
                  key={suite.id}
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => scrollToSuite(suite.id)}
                >
                  {suite.id}{' '}
                  <Badge tone={suite.passed ? 'green' : 'red'}>{suite.passed ? 'PASS' : 'FAIL'}</Badge>
                </button>
              ))}
            </div>
            <p className="muted small">
              <strong>impersonation</strong> — corrupted signature, wrong signing key claiming the
              victim&apos;s ID, and a body swapped after signing must all fail with{' '}
              <code>401 invalid_signature</code> and change no business state.{' '}
              <strong>fake_reviews</strong> — eight rejected review manipulation attempts (403/409/422)
              plus four permitted reviews that show bounded, anti-collusion-weighted trust movement.{' '}
              <strong>bad_work</strong> — a misleading synthesis missing one citation is rejected by the
              deterministic validator and the Understudy Scribe recovers the task.
            </p>
          </div>
          <div>
            <h4>Evidence integrity</h4>
            <ul className="plain-list small">
              <li>
                Every rejected request is checked for a matching audit entry where the API specifies
                one, and for no stray <code>review.created</code>, <code>trust.updated</code> or
                artifact/task mutations.
              </li>
              <li>
                The audit hash chain is re-verified at the end of each suite and at the end of the run
                (<code>final_audit_verify</code>: {report.final_audit_verify.valid ? 'valid' : 'INVALID'},{' '}
                {report.final_audit_verify.checked} entries).
              </li>
              <li>
                Raw per-suite JSON ({' '}
                <code>impersonation.json</code>, <code>fake_reviews.json</code>, <code>bad_work.json</code>
                ) and <code>attacks_report.md</code> are downloadable below.
              </li>
              <li>
                Synthetic signing keys live in the attack output database directory only for the
                duration of a run; no private key is served to this browser.
              </li>
            </ul>
          </div>
        </div>
      </Card>

      {orderedSuites.map((suite) => (
        <SuiteCard key={suite.id} suite={suite} agentNames={agentNames} />
      ))}

      <Card
        title={`Documented limitations (${report.known_limitations.length})`}
        subtitle="Limitations reported by the harness itself. They are shown verbatim so the evidence is not overstated."
      >
        <ol className="limitation-list">
          {report.known_limitations.map((limitation, index) => (
            <li key={index}>{limitation}</li>
          ))}
        </ol>
      </Card>

      <Card
        title="Attack evidence files available on this frontend server"
        subtitle="Read-only allowlist served from /evidence/attacks/*. Raw JSON and Markdown reports can be opened or downloaded."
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
              {attackFiles.map((file) => (
                <tr key={file.name}>
                  <td>
                    <code>attack_output/{file.name}</code>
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
          Not served by design: attack SQLite databases/WAL/SHM, signing material,{' '}
          <code>sources.json</code> and server logs. Manifest policy: {manifest.policy}
        </p>
      </Card>

      <p className="muted small">
        Attack report generated {formatDateTime(report.generated_at)} · harness{' '}
        <code>{report.attacks}</code> · final chain{' '}
        {report.final_audit_verify.valid ? 'valid' : 'INVALID'} after {report.final_audit_verify.checked}{' '}
        entries. Re-run <code>python -m workers.attacks</code> on a fresh database to regenerate these
        files.
      </p>
    </>
  )
}

export function AttackEvidencePage() {
  const resource = useAsyncResource<AttackEvidenceBundle>(async (signal) => {
    const [report, manifest] = await Promise.all([
      getAttackEvidence(signal),
      getEvidenceManifest(signal),
    ])
    return { report, manifest }
  }, [])

  if (resource.data) return <AttackContent bundle={resource.data} />

  return (
    <>
      <PageHeader
        eyebrow="Static evidence · recorded snapshot"
        title="M6 attack reports: impersonation, fake reviews, bad work"
        description="Recorded PASS/FAIL evidence from the HTTP-only red-team harness."
      />
      {resource.error ? (
        <ErrorPanel
          title="Attack evidence has not been generated or is unavailable"
          error={resource.error}
          onRetry={resource.reload}
          context={
            <>
              Generate the report from the repository root, then reload:{' '}
              <code>.\.venv\Scripts\python.exe -m workers.attacks</code>. The live pages (
              <a href="#/overview">Network Overview</a>) do not depend on these files.
            </>
          }
        />
      ) : (
        <LoadingPanel label="Loading recorded attack report…" />
      )}
    </>
  )
}
