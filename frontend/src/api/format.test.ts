import { describe, expect, it } from 'vitest'

import { ApiError } from './client'
import {
  auditActionTone,
  compactValue,
  describeError,
  fixed,
  formatBytes,
  formatRelative,
  humanizeExclusionReason,
  humanizeStatusReason,
  isActiveTask,
  pct,
  ratingToScore,
  shortId,
  signed,
  starRating,
  titleCase,
} from './format'

describe('number and value formatting', () => {
  it('formats numbers with fixed digits and blank for missing values', () => {
    expect(fixed(0.846123, 4)).toBe('0.8461')
    expect(fixed(1, 2)).toBe('1.00')
    expect(fixed(null)).toBe('—')
    expect(fixed(undefined)).toBe('—')
    expect(fixed(Number.NaN)).toBe('—')
  })

  it('prefixes positive signed values with a plus', () => {
    expect(signed(0.125, 4)).toBe('+0.1250')
    expect(signed(-0.05, 4)).toBe('-0.0500')
    expect(signed(0, 4)).toBe('0.0000')
    expect(signed(null)).toBe('—')
  })

  it('formats percentages from fractions', () => {
    expect(pct(0.756)).toBe('76%')
    expect(pct(0.756, 1)).toBe('75.6%')
    expect(pct(null)).toBe('—')
  })

  it('shortens ids and keeps short ones intact', () => {
    expect(shortId('abcdef1234567890', 8)).toBe('abcdef12')
    expect(shortId('short', 8)).toBe('short')
    expect(shortId('')).toBe('—')
    expect(shortId(undefined)).toBe('—')
  })

  it('formats byte sizes', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1023)).toBe('1023 B')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(5 * 1024 * 1024)).toBe('5.00 MB')
    expect(formatBytes(null)).toBe('—')
  })

  it('renders star ratings clamped to 0..5 and maps them to a 0..1 score', () => {
    expect(starRating(5)).toBe('★★★★★')
    expect(starRating(3)).toBe('★★★☆☆')
    expect(starRating(9)).toBe('★★★★★')
    expect(starRating(-2)).toBe('☆☆☆☆☆')
    expect(ratingToScore(1)).toBe(0)
    expect(ratingToScore(3)).toBe(0.5)
    expect(ratingToScore(5)).toBe(1)
  })

  it('humanizes relative timestamps against a fixed clock', () => {
    const now = Date.parse('2026-12-28T12:00:00Z')
    expect(formatRelative(null, now)).toBe('never')
    expect(formatRelative('2026-12-28T11:59:58Z', now)).toBe('just now')
    expect(formatRelative('2026-12-28T11:59:30Z', now)).toBe('30s ago')
    expect(formatRelative('2026-12-28T11:55:00Z', now)).toBe('5m ago')
    expect(formatRelative('2026-12-28T09:00:00Z', now)).toBe('3h ago')
    expect(formatRelative('2026-12-26T12:00:00Z', now)).toBe('2d ago')
  })

  it('title-cases snake/kebab values', () => {
    expect(titleCase('awaiting_acceptance')).toBe('Awaiting Acceptance')
    expect(titleCase('work:write')).toBe('Work:write')
  })

  it('compacts arbitrary values for key-value cells', () => {
    expect(compactValue(null)).toBe('—')
    expect(compactValue('text')).toBe('text')
    expect(compactValue(3)).toBe('3')
    expect(compactValue(true)).toBe('true')
    expect(compactValue({ a: 1 })).toBe('{"a":1}')
  })
})

describe('status helpers', () => {
  it('classifies active versus terminal task statuses', () => {
    expect(isActiveTask({ status: 'open' })).toBe(true)
    expect(isActiveTask({ status: 'awaiting_acceptance' })).toBe(true)
    expect(isActiveTask({ status: 'completed' })).toBe(false)
    expect(isActiveTask({ status: 'cancelled' })).toBe(false)
  })

  it('maps audit actions to tones used by the UI', () => {
    expect(auditActionTone('system.estop_activated')).toBe('red')
    expect(auditActionTone('system.estop_blocked')).toBe('red')
    expect(auditActionTone('system.estop_cleared')).toBe('green')
    expect(auditActionTone('auth.failed')).toBe('amber')
    expect(auditActionTone('review.rejected')).toBe('red')
    expect(auditActionTone('submission.rejected')).toBe('red')
    expect(auditActionTone('trust.updated')).toBe('purple')
    expect(auditActionTone('review.created')).toBe('blue')
    expect(auditActionTone('submission.accepted')).toBe('green')
    expect(auditActionTone('task.cancelled')).toBe('amber')
    expect(auditActionTone('agent.registered')).toBe('neutral')
  })

  it('explains backend discovery exclusion reason codes verbatim without re-deciding eligibility', () => {
    expect(humanizeExclusionReason('missing_capability:synthesis')).toBe('Missing capability “synthesis”')
    expect(humanizeExclusionReason('missing_permission:work:write')).toBe('Missing permission “work:write”')
    expect(humanizeExclusionReason('trust_below_threshold:0.3<0.5')).toBe(
      'Trust 0.3 is below the task minimum 0.5',
    )
    expect(humanizeExclusionReason('trust_below_threshold:odd')).toBe('Trust below threshold (odd)')
    expect(humanizeExclusionReason('agent_suspended')).toBe('Agent is suspended')
    expect(humanizeExclusionReason('agent_offline')).toBe('Agent is offline (no recent heartbeat)')
    expect(humanizeExclusionReason('agent_busy')).toBe('Busy with another active assignment')
    expect(humanizeExclusionReason('agent_failed_on_task')).toBe('Previously failed on this task')
    expect(humanizeExclusionReason('agent_already_assigned_to_task')).toBe('Already assigned to this task')
    expect(humanizeExclusionReason('some_future_reason:x')).toBe('some_future_reason:x')
  })

  it('explains backend assignment status reasons', () => {
    expect(humanizeStatusReason(null)).toBe('—')
    expect(humanizeStatusReason('validation_failed:synthesis_v1:citations.coverage')).toBe(
      'Rejected by deterministic validator synthesis_v1 — citations.coverage',
    )
    expect(humanizeStatusReason('human_rejected:outdated')).toBe('Rejected by human reviewer — outdated')
    expect(humanizeStatusReason('human_rejected')).toBe('Rejected by human reviewer')
    expect(humanizeStatusReason('superseded:human_rejected:outdated')).toBe(
      'superseded:human_rejected:outdated',
    )
  })
})

describe('describeError', () => {
  it('describes API errors with envelope details and validation issues', () => {
    const validation = new ApiError(422, 'validation_error', 'Request validation failed.', [
      { loc: ['body', 'reason'], msg: 'String should have at least 1 character' },
      { loc: ['body'], msg: 'Invalid body' },
      'not-an-object',
    ])
    const described = describeError(validation)
    expect(described.title).toBe('Validation failed')
    expect(described.message).toBe('Request validation failed.')
    expect(described.code).toBe('validation_error')
    expect(described.items).toEqual([
      'reason: String should have at least 1 character',
      'Invalid body',
    ])
  })

  it('titles status codes and network failures', () => {
    expect(describeError(new ApiError(0, 'network_error', 'offline')).title).toBe(
      'AgentMesh API unreachable',
    )
    expect(describeError(new ApiError(401, 'admin_auth_invalid', 'bad token')).title).toBe(
      'Operator authentication failed',
    )
    expect(describeError(new ApiError(409, 'conflict', 'nope')).title).toBe(
      'Operation conflicts with current state',
    )
    expect(describeError(new ApiError(423, 'emergency_stop_active', 'stopped')).title).toBe(
      'Blocked by emergency stop',
    )
    expect(describeError(new ApiError(500, 'server_error', 'boom')).title).toBe('Server error')
  })

  it('handles plain errors and non-error values', () => {
    expect(describeError(new Error('plain failure'))).toEqual({
      title: 'Unexpected error',
      message: 'plain failure',
      code: null,
      items: [],
    })
    expect(describeError('text')).toEqual({
      title: 'Unexpected error',
      message: 'text',
      code: null,
      items: [],
    })
  })
})
