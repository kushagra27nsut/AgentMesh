import { describe, expect, it } from 'vitest'

import type { TaskAssignment } from '../api/types'
import { attemptsByRole, latestByRole, sortAssignments } from './TaskViews'

function assignment(overrides: Partial<TaskAssignment> & Pick<TaskAssignment, 'id' | 'role'>): TaskAssignment {
  return {
    task_id: 'task-1',
    required_capability: 'research',
    agent_id: `agent-${overrides.id}`,
    agent_name: `Agent ${overrides.id}`,
    status: 'completed',
    match_score: 0.8,
    match_factors: [],
    is_understudy: false,
    assigned_at: '2026-12-28T10:00:00Z',
    started_at: null,
    completed_at: null,
    updated_at: '2026-12-28T10:00:00Z',
    status_reason: null,
    ...overrides,
  }
}

const scout = assignment({ id: 'a-scout', role: 'scout', assigned_at: '2026-12-28T10:00:02Z' })
const scribePrimary = assignment({
  id: 'b-scribe-primary',
  role: 'scribe',
  status: 'failed',
  assigned_at: '2026-12-28T10:00:01Z',
  status_reason: 'validation_failed:synthesis_v1:citations.coverage',
})
const scribeUnderstudy = assignment({
  id: 'c-scribe-understudy',
  role: 'scribe',
  is_understudy: true,
  assigned_at: '2026-12-28T10:01:00Z',
})
const auditor = assignment({ id: 'd-auditor', role: 'auditor', assigned_at: '2026-12-28T10:00:03Z' })

describe('assignment ordering helpers', () => {
  it('sorts assignments by role order, then assigned time, without mutating the input', () => {
    const input = [scribeUnderstudy, auditor, scout, scribePrimary]
    const snapshot = [...input]
    expect(sortAssignments(input).map((a) => a.id)).toEqual([
      'a-scout',
      'b-scribe-primary',
      'c-scribe-understudy',
      'd-auditor',
    ])
    expect(input).toEqual(snapshot)
  })

  it('groups all attempts per role in chronological order (primary before understudy)', () => {
    const grouped = attemptsByRole([scribeUnderstudy, scout, scribePrimary, auditor])
    expect([...grouped.keys()]).toEqual(['scout', 'scribe', 'auditor'])
    expect(grouped.get('scribe')?.map((a) => a.id)).toEqual(['b-scribe-primary', 'c-scribe-understudy'])
    expect(grouped.get('scout')?.map((a) => a.id)).toEqual(['a-scout'])
  })

  it('returns only the latest attempt per role in role order', () => {
    const latest = latestByRole([scribePrimary, auditor, scribeUnderstudy, scout])
    expect(latest.map((a) => a.id)).toEqual(['a-scout', 'c-scribe-understudy', 'd-auditor'])
    expect(latest[1].is_understudy).toBe(true)
  })

  it('breaks same-role, same-time ties by assignment id', () => {
    const first = assignment({ id: 'z', role: 'scout', assigned_at: '2026-12-28T10:00:00Z' })
    const second = assignment({ id: 'a', role: 'scout', assigned_at: '2026-12-28T10:00:00Z' })
    expect(sortAssignments([first, second]).map((a) => a.id)).toEqual(['a', 'z'])
  })

  it('handles an empty assignment list', () => {
    expect(sortAssignments([])).toEqual([])
    expect(attemptsByRole([]).size).toBe(0)
    expect(latestByRole([])).toEqual([])
  })
})
