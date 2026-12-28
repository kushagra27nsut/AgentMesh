import { fixed, signed } from '../api/format'
import type { Reputation } from '../api/types'
import { Badge, Meter } from './ui'

/**
 * Trust bar: fill = final derived trust score, tick = outcome-derived score.
 * The gap between tick and bar end is the bounded review adjustment.
 */
export function TrustBar({
  trustScore,
  outcomeScore,
  adjustment,
}: {
  trustScore: number
  outcomeScore?: number
  adjustment?: number
}) {
  const hasBreakdown = outcomeScore !== undefined && adjustment !== undefined
  return (
    <div className="trust-bar">
      <Meter
        value={trustScore}
        marker={outcomeScore}
        tone="teal"
        label={`Final trust ${fixed(trustScore, 4)} of 1${
          outcomeScore !== undefined ? `; outcome score ${fixed(outcomeScore, 4)}` : ''
        }`}
      />
      {hasBreakdown && (
        <div className="trust-bar-caption">
          <span>
            Outcome <strong>{fixed(outcomeScore, 4)}</strong>
          </span>
          <span>
            Final trust <strong>{fixed(trustScore, 4)}</strong>
          </span>
          <span className={adjustment === 0 ? 'muted' : adjustment > 0 ? 'text-green' : 'text-amber'}>
            Reviews <strong>{signed(adjustment, 4)}</strong>
          </span>
        </div>
      )}
    </div>
  )
}

/** Compact trust summary used on agent cards. */
export function TrustCompact({
  trustScore,
  reputation,
}: {
  trustScore: number
  reputation: Reputation
}) {
  return (
    <div className="trust-compact">
      <div className="trust-compact-score">
        <span className="trust-value" title={`Exact trust score ${trustScore}`}>
          {fixed(trustScore, 4)}
        </span>
        <span className="trust-value-label">trust score</span>
      </div>
      <TrustBar
        trustScore={trustScore}
        outcomeScore={reputation.outcome_score}
        adjustment={reputation.review_adjustment}
      />
      <div className="trust-compact-facts">
        <Badge tone="blue" title="Verified successes: completed assignment with an accepted artifact">
          Outcomes {reputation.successes}✓ / {reputation.failures}✗
        </Badge>
        <Badge
          tone={reputation.review_count > 0 ? 'purple' : 'neutral'}
          title="Task-linked reviews received (subjective, bounded)"
        >
          Reviews {reputation.review_count} · weight {fixed(reputation.review_weight, 2)}
        </Badge>
      </div>
    </div>
  )
}

/**
 * Full explainable trust breakdown: objective outcomes on the left and
 * subjective, bounded review pressure on the right.
 */
export function TrustBreakdownPanel({
  trustScore,
  reputation,
}: {
  trustScore: number
  reputation: Reputation
}) {
  const {
    bootstrap_trust_score: bootstrap,
    successes,
    failures,
    outcome_score: outcome,
    review_count: reviewCount,
    review_weight: reviewWeight,
    review_score: reviewScore,
    review_confidence: confidence,
    review_adjustment: adjustment,
  } = reputation

  return (
    <div className="trust-breakdown">
      <div className="trust-col trust-col-outcome">
        <div className="trust-col-head">
          <h3>Objective outcomes</h3>
          <Badge tone="blue">Verified artifacts · primary</Badge>
        </div>
        <dl className="mini-stats">
          <div>
            <dt>Successes</dt>
            <dd>{successes}</dd>
          </div>
          <div>
            <dt>Failures</dt>
            <dd>{failures}</dd>
          </div>
          <div>
            <dt>Bootstrap prior</dt>
            <dd>{fixed(bootstrap, 4)}</dd>
          </div>
          <div>
            <dt>Outcome score</dt>
            <dd>{fixed(outcome, 6)}</dd>
          </div>
        </dl>
        <p className="formula-line">
          <code>
            ({successes} + 2.0 × {fixed(bootstrap, 4)}) / ({successes} + {failures} + 2.0) ={' '}
            {fixed(outcome, 6)}
          </code>
        </p>
        <p className="trust-note">
          Only artifacts count: a completed assignment with an accepted artifact is a success; a
          failed assignment with a rejected artifact is a failure. Cancelled or manually moved work
          is neutral.
        </p>
      </div>

      <div className="trust-col trust-col-review">
        <div className="trust-col-head">
          <h3>Subjective reviews</h3>
          <Badge tone="purple">Bounded · secondary</Badge>
        </div>
        <dl className="mini-stats">
          <div>
            <dt>Reviews received</dt>
            <dd>{reviewCount}</dd>
          </div>
          <div>
            <dt>Total weight</dt>
            <dd>{fixed(reviewWeight, 4)}</dd>
          </div>
          <div>
            <dt>Review score</dt>
            <dd>{reviewScore === null ? '—' : fixed(reviewScore, 4)}</dd>
          </div>
          <div>
            <dt>Confidence</dt>
            <dd>{fixed(confidence, 4)}</dd>
          </div>
        </dl>
        <p className="formula-line">
          <code>
            adjustment = 0.25 × {fixed(confidence, 4)} × (
            {reviewScore === null ? 'no score' : `${fixed(reviewScore, 4)} − ${fixed(outcome, 4)}`}) ={' '}
            {signed(adjustment, 6)}
          </code>
        </p>
        <p className="trust-note">
          Reviews never set trust. Each 1–5 rating maps to 0–1, is multiplied by an anti-collusion
          weight, and the total adjustment is capped at ±0.25 of the outcome score (saturating at 2.0
          total weight).
        </p>
      </div>

      <div className="trust-col trust-col-final">
        <div className="trust-col-head">
          <h3>Final trust</h3>
          <Badge tone="teal">Derived, never directly set</Badge>
        </div>
        <div className="final-trust-value" title={`Exact: ${trustScore}`}>
          {fixed(trustScore, 4)}
        </div>
        <p className="formula-line">
          <code>
            clamp({fixed(outcome, 4)} + {signed(adjustment, 4)}, 0, 1) = {fixed(trustScore, 6)}
          </code>
        </p>
        <TrustBar trustScore={trustScore} outcomeScore={outcome} adjustment={adjustment} />
        <p className="trust-note">
          A failed outcome cannot be reviewed away: with a low outcome score, even positive reviews
          leave trust low.
        </p>
      </div>
    </div>
  )
}
