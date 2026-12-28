import { fixed, formatDateTime, ratingToScore, shortId, starRating } from '../api/format'
import type { Review } from '../api/types'
import { Badge } from './ui'

function flagLabel(key: string, value: unknown): string | null {
  if (key === 'same_owner' && value === true) return 'same owner discount ×0.25'
  if (key === 'reciprocal' && value === true) return 'reciprocal discount ×0.25'
  if (key === 'base_weight' && value === 1) return 'base weight ×1.0'
  if (key === 'weight') return null
  if (key === 'rating' || key === 'comment' || key === 'review_id') return null
  if (key === 'reviewer_agent_id' || key === 'reviewee_agent_id' || key === 'task_id') return null
  if (typeof value === 'boolean') return value ? key.replace(/_/g, ' ') : null
  return null
}

/**
 * Task-linked reviews. Every review is a subjective signal: bounded by the
 * anti-collusion weight and never able to set trust directly.
 */
export function ReviewList({
  reviews,
  auditByReviewId,
  agentNames,
  showTask = false,
  emptyText = 'No reviews have been submitted for this task.',
}: {
  reviews: Review[]
  auditByReviewId?: Map<string, Record<string, unknown>>
  agentNames?: Map<string, string>
  showTask?: boolean
  emptyText?: string
}) {
  if (reviews.length === 0) {
    return (
      <div className="empty-inline">
        <span>{emptyText}</span>
        <span className="muted">
          Reviews are only accepted after a task is completed and only between completed
          participants.
        </span>
      </div>
    )
  }

  return (
    <ul className="review-list">
      {reviews.map((review) => {
        const audit = auditByReviewId?.get(review.id)
        const flags: string[] = []
        if (audit) {
          for (const [key, value] of Object.entries(audit)) {
            const label = flagLabel(key, value)
            if (label) flags.push(label)
          }
        }
        const reviewer =
          review.reviewer_name || agentNames?.get(review.reviewer_agent_id) || shortId(review.reviewer_agent_id)
        const reviewee =
          review.reviewee_name || agentNames?.get(review.reviewee_agent_id) || shortId(review.reviewee_agent_id)
        return (
          <li key={review.id} className="review-card">
            <div className="review-head">
              <div className="review-rating">
                <span className="stars" aria-label={`${review.rating} out of 5`}>
                  {starRating(review.rating)}
                </span>
                <strong>{review.rating}/5</strong>
                <span className="muted">→ score {fixed(ratingToScore(review.rating), 2)}</span>
              </div>
              <div className="badge-row">
                <Badge tone="purple" title={`Exact effective weight: ${review.weight}`}>
                  effective weight {fixed(review.weight, 2)}
                </Badge>
                <Badge tone="neutral" title="Subjective signal, bounded at ±0.25 of outcome score">
                  subjective · bounded
                </Badge>
              </div>
            </div>
            <div className="review-route">
              <strong>{reviewer}</strong> <span aria-hidden="true">→</span>{' '}
              <strong>{reviewee}</strong>
              {showTask && review.task_id && (
                <span className="muted"> · task <code>{shortId(review.task_id)}</code></span>
              )}
            </div>
            {review.comment && <p className="review-comment">“{review.comment}”</p>}
            <div className="review-foot">
              <time dateTime={review.created_at}>{formatDateTime(review.created_at)}</time>
              {flags.length > 0 && (
                <span className="review-flags">
                  {flags.map((flag) => (
                    <Badge key={flag} tone="amber">
                      {flag}
                    </Badge>
                  ))}
                </span>
              )}
            </div>
          </li>
        )
      })}
    </ul>
  )
}
