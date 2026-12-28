import { describe, expect, it } from 'vitest'

import { parseHash } from './useHashRoute'

describe('parseHash', () => {
  it('parses the empty hash as the root route', () => {
    expect(parseHash('')).toEqual({ path: '/', segments: [] })
    expect(parseHash('#')).toEqual({ path: '/', segments: [] })
    expect(parseHash('#/')).toEqual({ path: '/', segments: [] })
  })

  it('parses top-level and nested routes', () => {
    expect(parseHash('#/overview')).toEqual({ path: '/overview', segments: ['overview'] })
    expect(parseHash('#/tasks/task-123')).toEqual({ path: '/tasks/task-123', segments: ['tasks', 'task-123'] })
    expect(parseHash('#/evidence/demo')).toEqual({ path: '/evidence/demo', segments: ['evidence', 'demo'] })
  })

  it('tolerates a missing slash, trailing slashes and query strings', () => {
    expect(parseHash('#overview')).toEqual({ path: '/overview', segments: ['overview'] })
    expect(parseHash('#/agents///')).toEqual({ path: '/agents', segments: ['agents'] })
    expect(parseHash('#/tasks/t-1?tab=artifacts')).toEqual({
      path: '/tasks/t-1',
      segments: ['tasks', 't-1'],
    })
  })

  it('decodes URI components and keeps malformed segments unchanged', () => {
    expect(parseHash('#/tasks/task%201')).toEqual({ path: '/tasks/task 1', segments: ['tasks', 'task 1'] })
    expect(parseHash('#/tasks/%E0%A4%A')).toEqual({ path: '/tasks/%E0%A4%A', segments: ['tasks', '%E0%A4%A'] })
  })
})
