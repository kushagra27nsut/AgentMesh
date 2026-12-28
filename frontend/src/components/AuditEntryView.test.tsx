import { describe, expect, it } from 'vitest'

import { summarizeAuditData } from './AuditEntryView'

describe('summarizeAuditData', () => {
  it('returns no items when data is missing', () => {
    expect(summarizeAuditData('task.created', undefined)).toEqual([])
  })

  it('summarizes e-stop activation and clearing with the operator reason', () => {
    const items = summarizeAuditData('system.estop_activated', {
      reason: 'unsafe behaviour',
      at: '2026-12-28T10:00:00Z',
    })
    expect(items).toEqual([
      { label: 'reason', value: 'unsafe behaviour', tone: 'red' },
      { label: 'at', value: '2026-12-28T10:00:00Z', tone: undefined },
    ])

    expect(summarizeAuditData('system.estop_cleared', {})).toEqual([
      { label: 'reason', value: 'no reason given', tone: undefined },
    ])
  })

  it('summarizes blocked mutations with operation, request and e-stop reason', () => {
    const items = summarizeAuditData('system.estop_blocked', {
      operation: 'task.create',
      method: 'POST',
      path: '/api/v1/tasks',
      estop_reason: 'drill',
    })
    expect(items).toEqual([
      { label: 'blocked operation', value: 'task.create', tone: 'red' },
      { label: 'request', value: 'POST /api/v1/tasks', tone: undefined },
      { label: 'e-stop reason', value: 'drill', tone: undefined },
    ])
  })

  it('summarizes agent updates with before/after changes and resolved target name', () => {
    const names = new Map([['agent-1', 'Quill Primary']])
    const items = summarizeAuditData(
      'agent.updated',
      {
        changes: {
          status: { from: 'active', to: 'suspended' },
          permissions: { from: ['discover', 'work:read', 'work:write'], to: ['discover', 'work:read'] },
        },
        target_agent_id: 'agent-1',
      },
      names,
    )
    expect(items).toEqual([
      {
        label: 'changes',
        value:
          'status: active → suspended; permissions: ["discover","work:read","work:write"] → ["discover","work:read"]',
        tone: 'amber',
      },
      { label: 'target', value: 'Quill Primary', tone: undefined },
    ])
  })

  it('summarizes task.assigned and highlights understudy rematches', () => {
    const names = new Map([['agent-0', 'Atlas Scout']])
    const items = summarizeAuditData(
      'task.assigned',
      {
        assignments: [
          { role: 'scout', agent_id: 'agent-0', is_understudy: false },
          { role: 'scribe', agent_id: 'agent-understudy', is_understudy: true },
        ],
        report: { summary: 'Assigned 2 roles' },
      },
      names,
    )
    expect(items).toEqual([
      { label: 'assigned', value: 'scout → Atlas Scout', tone: 'green' },
      { label: 'understudy assigned', value: 'scribe → agent-un (understudy)', tone: 'purple' },
      { label: 'report', value: 'Assigned 2 roles', tone: undefined },
    ])
  })

  it('summarizes rejected submissions with validator errors and reason', () => {
    const items = summarizeAuditData('submission.rejected', {
      role: 'scribe',
      artifact_type: 'synthesis',
      validator: 'synthesis_v1',
      errors: ['citations.coverage'],
      reason: 'validation_failed:synthesis_v1:citations.coverage',
    })
    expect(items).toEqual([
      { label: 'role', value: 'scribe', tone: undefined },
      { label: 'artifact', value: 'synthesis', tone: undefined },
      { label: 'validator', value: 'synthesis_v1', tone: undefined },
      { label: 'errors', value: 'citations.coverage', tone: 'red' },
      {
        label: 'reason',
        value: 'validation_failed:synthesis_v1:citations.coverage',
        tone: 'red',
      },
    ])
  })

  it('summarizes trust updates with the evidence breakdown', () => {
    const items = summarizeAuditData('trust.updated', {
      agent_id: 'agent-1',
      from: 0.92,
      to: 0.613333,
      reason: 'submission_rejected',
      successes: 0,
      failures: 1,
      review_adjustment: 0,
    })
    expect(items).toEqual([
      { label: 'agent', value: 'agent-1', tone: undefined },
      { label: 'trust', value: '0.9200 → 0.6133', tone: 'purple' },
      { label: 'reason', value: 'submission_rejected', tone: undefined },
      { label: 'evidence', value: '0✓ / 1✗ · review adj 0.0000', tone: undefined },
    ])
  })

  it('summarizes reviews including anti-collusion flags', () => {
    const items = summarizeAuditData('review.created', {
      reviewer_agent_id: 'agent-a',
      reviewee_agent_id: 'agent-b',
      rating: 5,
      weight: 0.25,
      same_owner: true,
      reciprocal: false,
    })
    expect(items).toEqual([
      { label: 'review', value: 'agent-a → agent-b', tone: 'blue' },
      { label: 'rating', value: '5/5', tone: undefined },
      { label: 'weight', value: '0.25', tone: 'purple' },
      { label: 'anti-collusion', value: 'same owner ×0.25', tone: 'amber' },
    ])
  })

  it('summarizes review rejections without inventing a rating', () => {
    const items = summarizeAuditData('review.rejected', {
      reviewer_agent_id: 'agent-1',
      reviewee_agent_id: 'agent-2',
      reason: 'self_review',
    })
    expect(items).toEqual([
      { label: 'review', value: 'agent-1 → agent-2', tone: undefined },
      { label: 'reason', value: 'self_review', tone: 'red' },
    ])
  })

  it('falls back to scalar data fields for unknown actions', () => {
    const items = summarizeAuditData('some.future_action', {
      status: 'ok',
      count: 2,
      nested: { ignored: true },
      empty: null,
      flag: false,
    })
    expect(items).toEqual([
      { label: 'status', value: 'ok', tone: undefined },
      { label: 'count', value: '2', tone: undefined },
      { label: 'flag', value: 'false', tone: undefined },
    ])
  })
})
