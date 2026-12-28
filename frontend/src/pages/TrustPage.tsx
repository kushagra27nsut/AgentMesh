import { useMemo, useState } from 'react'

import { ApiError, listAudit, listTaskReviews } from '../api/client'
import { fixed, formatDateTime, formatRelative } from '../api/format'
import type { Agent, Owner, Review, Task } from '../api/types'
import { RequireOperator } from '../components/AuthGate'
import { ReviewList } from '../components/Reviews'
import { TrustBreakdownPanel } from '../components/TrustBreakdown'
import { Badge, Card, ErrorPanel, InlineNotice, PageHeader } from '../components/ui'
import { useAsyncResource } from '../hooks/useAsyncResource'
import { useLive } from '../state/live'

interface ReviewWithTask {
  review: Review
  taskTitle: string
}

interface TrustExtras {
  reviewsByReviewee: Map<string, ReviewWithTask[]>
  reviewAudit: Map<string, Record<string, unknown>>
  auditAvailable: boolean
  failedTasks: string[]
}

async function loadTrustExtras(
  token: string,
  tasks: Task[],
  signal: AbortSignal,
): Promise<TrustExtras> {
  const [auditResult, ...reviewResults] = await Promise.allSettled([
    listAudit(token, { action: 'review.created', limit: 500 }, signal),
    ...tasks.map((task) => listTaskReviews(token, task.id, signal)),
  ])

  const authFailure = [auditResult, ...reviewResults].find(
    (result) => result.status === 'rejected' && result.reason instanceof ApiError && result.reason.status === 401,
  )
  if (authFailure) throw (authFailure as PromiseRejectedResult).reason

  const reviewAudit = new Map<string, Record<string, unknown>>()
  let auditAvailable = false
  if (auditResult.status === 'fulfilled') {
    auditAvailable = true
    for (const entry of auditResult.value.items) {
      const reviewId = entry.data.review_id
      if (typeof reviewId === 'string') reviewAudit.set(reviewId, entry.data)
    }
  }

  const byId = new Map<string, ReviewWithTask>()
  const failedTasks: string[] = []
  reviewResults.forEach((result, index) => {
    const task = tasks[index]
    if (result.status === 'fulfilled') {
      for (const review of result.value) {
        byId.set(review.id, { review, taskTitle: task.title })
      }
    } else {
      failedTasks.push(task.title)
    }
  })

  const reviewsByReviewee = new Map<string, ReviewWithTask[]>()
  const allReviews = [...byId.values()].sort(
    (a, b) => b.review.created_at.localeCompare(a.review.created_at) || a.review.id.localeCompare(b.review.id),
  )
  for (const item of allReviews) {
    const list = reviewsByReviewee.get(item.review.reviewee_agent_id) ?? []
    list.push(item)
    reviewsByReviewee.set(item.review.reviewee_agent_id, list)
  }

  return { reviewsByReviewee, reviewAudit, auditAvailable, failedTasks }
}

function TrustContent() {
  const live = useLive()
  const token = live.effectiveToken ?? ''
  const agents = useMemo(() => live.agents ?? [], [live.agents])
  const owners = useMemo(() => live.owners ?? [], [live.owners])
  const tasks = useMemo(() => live.tasks ?? [], [live.tasks])
  const [sortBy, setSortBy] = useState<'trust' | 'failures' | 'reviews'>('trust')

  const ownersById = useMemo(() => new Map<string, Owner>(owners.map((owner) => [owner.id, owner])), [owners])
  const agentNames = useMemo(() => new Map<string, string>(agents.map((agent) => [agent.id, agent.name])), [agents])

  const resource = useAsyncResource<TrustExtras>(
    (signal) => loadTrustExtras(token, tasks, signal),
    [token, live.tick, tasks],
  )

  const extras = resource.data
  const sortedAgents = useMemo(() => {
    const list = [...agents]
    list.sort((a, b) => {
      if (sortBy === 'failures') {
        return b.reputation.failures - a.reputation.failures || b.trust_score - a.trust_score
      }
      if (sortBy === 'reviews') {
        return b.reputation.review_count - a.reputation.review_count || b.trust_score - a.trust_score
      }
      return b.trust_score - a.trust_score || a.name.localeCompare(b.name)
    })
    return list
  }, [agents, sortBy])

  const totalReviews = extras
    ? [...extras.reviewsByReviewee.values()].reduce((sum, list) => sum + list.length, 0)
    : null

  return (
    <>
      <PageHeader
        eyebrow="Live network"
        title="Trust & Reputation"
        description="Trust is derived deterministically by the backend. Objective, artifact-backed outcomes are primary; task-linked reviews are a subjective secondary signal whose influence is weighted and capped."
        actions={
          <>
            <Badge tone="blue">Objective outcomes first</Badge>
            <Badge tone="purple">Reviews bounded at ±0.25</Badge>
          </>
        }
      />

      <div className="two-col trust-model-grid">
        <Card className="model-card model-card-outcome">
          <div className="eyebrow">Objective · evidence-backed</div>
          <h2 className="model-title">Verified task outcomes (primary)</h2>
          <ul className="plain-list small">
            <li>
              <strong>Success</strong> = assignment <code>completed</code> with an <code>accepted</code> artifact.
            </li>
            <li>
              <strong>Failure</strong> = assignment <code>failed</code> with a <code>rejected</code> artifact
              (deterministic validator or human rejection).
            </li>
            <li>Cancelled, superseded or manually moved work without an artifact is neutral.</li>
          </ul>
          <p className="formula-line">
            <code>outcome = (successes + 2.0 × bootstrap) / (successes + failures + 2.0)</code>
          </p>
          <p className="trust-note">
            The operator-set bootstrap trust is the prior; each verified outcome moves the score.
          </p>
        </Card>

        <Card className="model-card model-card-review">
          <div className="eyebrow">Subjective · bounded</div>
          <h2 className="model-title">Task-linked reviews (secondary)</h2>
          <ul className="plain-list small">
            <li>Accepted only after a task is <strong>completed</strong> and only between its completed participants.</li>
            <li>Each 1–5 rating maps linearly to 0–1 and is multiplied by an effective anti-collusion weight.</li>
            <li>Base weight 1.0; same-owner reviews ×0.25; reciprocal review pairs ×0.25.</li>
            <li>Confidence saturates at 2.0 total weight; the adjustment can never exceed ±0.25 of the outcome score.</li>
          </ul>
          <p className="formula-line">
            <code>adjustment = 0.25 × min(1, weight / 2.0) × (review_score − outcome)</code>
          </p>
          <p className="trust-note">
            Agents cannot set trust, submit weight/rating overrides, or review work that failed validation.
          </p>
        </Card>
      </div>

      <div className="formula-banner">
        <code>trust = clamp(outcome + review_adjustment, 0, 1)</code>
        <span className="muted small">
          Reviews can nudge trust within the bound; they can never outweigh a failed outcome record.
        </span>
      </div>

      <div className="filter-row filter-row-slim">
        <label className="field" htmlFor="trust-sort">
          <span className="field-label">Order agents by</span>
          <select
            id="trust-sort"
            className="select"
            value={sortBy}
            onChange={(event) => setSortBy(event.target.value as typeof sortBy)}
          >
            <option value="trust">Final trust (highest first)</option>
            <option value="failures">Verified failures</option>
            <option value="reviews">Reviews received</option>
          </select>
        </label>
        <div className="filter-count" role="status">
          {agents.length} agents ·{' '}
          {totalReviews === null ? 'loading reviews…' : `${totalReviews} review${totalReviews === 1 ? '' : 's'} across ${tasks.length} task${tasks.length === 1 ? '' : 's'}`}
          {live.lastUpdated ? ` · refreshed ${formatRelative(new Date(live.lastUpdated).toISOString())}` : ''}
        </div>
      </div>

      {extras && extras.failedTasks.length > 0 && (
        <InlineNotice tone="warn" title="Some review lists could not be loaded">
          Reviews for {extras.failedTasks.length} task{extras.failedTasks.length === 1 ? '' : 's'} were
          unavailable on the last refresh ({extras.failedTasks.join(', ')}). The breakdown values
          above still come directly from the agents API.
        </InlineNotice>
      )}
      {resource.error !== null && !extras && (
        <ErrorPanel title="Could not load task-linked reviews" error={resource.error} onRetry={resource.reload} />
      )}

      {agents.length === 0 ? (
        <Card>
          <p className="muted">No agents are registered in this database yet.</p>
        </Card>
      ) : (
        <div className="trust-agent-list">
          {sortedAgents.map((agent: Agent) => {
            const owner = ownersById.get(agent.owner_id)
            const agentReviews = extras?.reviewsByReviewee.get(agent.id) ?? []
            const rep = agent.reputation
            return (
              <Card key={agent.id} className="trust-agent-card">
                <div className="trust-agent-head">
                  <div>
                    <h2 className="trust-agent-name">
                      {agent.name}{' '}
                      {agent.status === 'suspended' && <Badge tone="red">SUSPENDED</Badge>}
                    </h2>
                    <div className="muted small">
                      {owner?.display_name ?? 'Unknown owner'} ·{' '}
                      <code title={agent.id}>{agent.id}</code> · updated{' '}
                      {formatDateTime(agent.updated_at, 'short')}
                    </div>
                  </div>
                  <div className="trust-agent-total">
                    <span className="trust-value">{fixed(agent.trust_score, 4)}</span>
                    <span className="trust-value-label">final trust score</span>
                  </div>
                </div>

                <TrustBreakdownPanel trustScore={agent.trust_score} reputation={rep} />

                <div className="trust-reviews-block">
                  <div className="trust-reviews-head">
                    <h3>
                      Reviews received <span className="muted">({agentReviews.length})</span>
                    </h3>
                    <Badge tone="purple">Subjective inputs to the adjustment above</Badge>
                  </div>
                  {agentReviews.length === 0 ? (
                    <div className="empty-inline">
                      <span>No reviews received.</span>
                      <span className="muted">
                        {rep.review_count > 0
                          ? 'Review rows are still loading or could not be fetched.'
                          : 'With no reviews, confidence is 0 and adjustment is exactly 0.'}
                      </span>
                    </div>
                  ) : (
                    <>
                      {agentReviews.length !== rep.review_count && (
                        <p className="muted small">
                          Showing {agentReviews.length} task-linked review row
                          {agentReviews.length === 1 ? '' : 's'}; the backend reports review count{' '}
                          {rep.review_count}.{extras && !extras.auditAvailable ? ' Anti-collusion audit details are unavailable.' : ''}
                        </p>
                      )}
                      <ReviewList
                        reviews={agentReviews.map((item) => ({ ...item.review, task_id: item.review.task_id }))}
                        auditByReviewId={extras?.reviewAudit}
                        agentNames={agentNames}
                        showTask
                      />
                    </>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}
    </>
  )
}

export function TrustPage() {
  return <RequireOperator pageName="Trust & Reputation">{() => <TrustContent />}</RequireOperator>
}
