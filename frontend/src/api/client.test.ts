import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  activateEstop,
  cancelTask,
  getHealth,
  getSystemStatus,
  listAudit,
  listTaskArtifacts,
  listTaskReviews,
  resumeEstop,
  updateAgent,
  verifyAudit,
} from './client'

interface FetchCall {
  url: string
  init: RequestInit
}

function mockFetch(handler: (url: string, init: RequestInit) => Response | Promise<Response>): FetchCall[] {
  const calls: FetchCall[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const requestInit = init ?? {}
      calls.push({ url, init: requestInit })
      return handler(url, requestInit)
    }),
  )
  return calls
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

beforeEach(() => {
  // client.ts schedules timeouts through `window.setTimeout`/`clearTimeout`.
  vi.stubGlobal('window', {
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('public API calls', () => {
  it('calls the proxied /api/v1 prefix without an Authorization header', async () => {
    const calls = mockFetch(() => jsonResponse({ status: 'ok' }))
    const health = await getHealth()
    expect(health).toEqual({ status: 'ok' })
    expect(calls[0].url).toBe('/api/v1/health')
    const headers = calls[0].init.headers as Record<string, string>
    expect(headers.Authorization).toBeUndefined()
    expect(calls[0].init.method).toBe('GET')
    expect(calls[0].init.cache).toBe('no-store')
  })

  it('reads the public system status endpoint', async () => {
    const calls = mockFetch(() => jsonResponse({ estop_active: false, server_time: '2026-12-28T00:00:00Z' }))
    const status = await getSystemStatus()
    expect(status.estop_active).toBe(false)
    expect(calls[0].url).toBe('/api/v1/system/status')
  })
})

describe('operator API calls', () => {
  it('sends the operator token as a bearer header and never in the URL', async () => {
    const calls = mockFetch(() => jsonResponse([]))
    await listAudit('operator-secret-token')
    expect(calls[0].url).toBe('/api/v1/audit')
    expect(calls[0].url).not.toContain('operator-secret-token')
    const headers = calls[0].init.headers as Record<string, string>
    expect(headers.Authorization).toBe('Bearer operator-secret-token')
  })

  it('encodes audit filters into the query string', async () => {
    const calls = mockFetch(() => jsonResponse({ items: [], next_after_id: null }))
    await listAudit('token', { afterId: 12, limit: 50, action: 'review.rejected', taskId: 'task-1' })
    const url = new URL(calls[0].url, 'http://localhost')
    expect(url.pathname).toBe('/api/v1/audit')
    expect(url.searchParams.get('after_id')).toBe('12')
    expect(url.searchParams.get('limit')).toBe('50')
    expect(url.searchParams.get('action')).toBe('review.rejected')
    expect(url.searchParams.get('task_id')).toBe('task-1')
  })

  it('omits zero afterId and empty audit filters', async () => {
    const calls = mockFetch(() => jsonResponse({ items: [], next_after_id: null }))
    await listAudit('token', { afterId: 0, action: '', taskId: undefined })
    expect(calls[0].url).toBe('/api/v1/audit')
  })

  it('sends e-stop activation with a JSON reason body', async () => {
    const calls = mockFetch(() => jsonResponse({ estop_active: true, estop_reason: 'drill' }))
    await activateEstop('token', 'drill')
    expect(calls[0].url).toBe('/api/v1/system/estop')
    expect(calls[0].init.method).toBe('POST')
    expect(calls[0].init.body).toBe(JSON.stringify({ reason: 'drill' }))
    const headers = calls[0].init.headers as Record<string, string>
    expect(headers['Content-Type']).toBe('application/json')
    expect(headers.Authorization).toBe('Bearer token')
  })

  it('sends a trimmed resume reason or an empty object when omitted', async () => {
    const calls = mockFetch(() => jsonResponse({ estop_active: false }))
    await resumeEstop('token', '  done  ')
    expect(calls[0].init.body).toBe(JSON.stringify({ reason: 'done' }))
    await resumeEstop('token', '   ')
    expect(calls[1].init.body).toBe('{}')
    await resumeEstop('token')
    expect(calls[2].init.body).toBe('{}')
  })

  it('encodes agent and task identifiers in paths', async () => {
    const calls = mockFetch((url) => {
      if (url.includes('/artifacts')) return jsonResponse([])
      if (url.includes('/reviews')) return jsonResponse([])
      return jsonResponse({})
    })
    await updateAgent('token', 'agent/one', { status: 'suspended' })
    await cancelTask('token', 'task two', '  operator stop ')
    await listTaskArtifacts('token', 'task-1')
    await listTaskReviews('token', 'task-1')
    expect(calls[0].url).toBe('/api/v1/agents/agent%2Fone')
    expect(calls[0].init.method).toBe('PATCH')
    expect(calls[0].init.body).toBe(JSON.stringify({ status: 'suspended' }))
    expect(calls[1].url).toBe('/api/v1/tasks/task%20two/cancel')
    expect(calls[1].init.method).toBe('POST')
    expect(calls[1].init.body).toBe(JSON.stringify({ reason: 'operator stop' }))
    expect(calls[2].url).toBe('/api/v1/tasks/task-1/artifacts')
    expect(calls[3].url).toBe('/api/v1/tasks/task-1/reviews')
  })

  it('verifies the audit chain', async () => {
    const calls = mockFetch(() => jsonResponse({ valid: true }))
    await verifyAudit('token')
    expect(calls[0].url).toBe('/api/v1/audit/verify')
  })
})

describe('error handling', () => {
  it('parses the backend error envelope into ApiError', async () => {
    mockFetch(() =>
      jsonResponse(
        { error: { code: 'emergency_stop_active', message: 'Emergency stop is active.', details: null } },
        423,
      ),
    )
    const error = await listAudit('token').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    const apiError = error as ApiError
    expect(apiError.status).toBe(423)
    expect(apiError.code).toBe('emergency_stop_active')
    expect(apiError.message).toBe('Emergency stop is active.')
    expect(apiError.isEstopBlocked).toBe(true)
    expect(apiError.isAuth).toBe(false)
    expect(apiError.isConflict).toBe(false)
  })

  it('flags auth and conflict errors', async () => {
    mockFetch(() => jsonResponse({ error: { code: 'admin_auth_invalid', message: 'bad token' } }, 401))
    const authError = (await listAudit('bad').catch((e: unknown) => e)) as ApiError
    expect(authError.isAuth).toBe(true)
    expect(authError.isEstopBlocked).toBe(false)

    mockFetch(() => jsonResponse({ error: { code: 'task_not_cancellable', message: 'nope' } }, 409))
    const conflict = (await cancelTask('token', 't1').catch((e: unknown) => e)) as ApiError
    expect(conflict.isConflict).toBe(true)
  })

  it('exposes validation issues only for validation_error responses', async () => {
    mockFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'validation_error',
            message: 'Request validation failed.',
            details: [
              { loc: ['body', 'reason'], msg: 'too short', type: 'string_too_short' },
              { loc: ['body', 'limit'], msg: 'too large', type: 'less_than_equal' },
            ],
          },
        },
        422,
      ),
    )
    const error = (await activateEstop('token', '').catch((e: unknown) => e)) as ApiError
    expect(error.status).toBe(422)
    expect(error.validationIssues).toHaveLength(2)
    expect(error.validationIssues[0].loc).toEqual(['body', 'reason'])
    expect(error.validationIssues[0].msg).toBe('too short')

    mockFetch(() => jsonResponse({ error: { code: 'conflict', message: 'x', details: [] } }, 409))
    const other = (await listAudit('token').catch((e: unknown) => e)) as ApiError
    expect(other.validationIssues).toEqual([])
  })

  it('maps non-JSON gateway failures to API-unreachable errors', async () => {
    mockFetch(() => new Response('', { status: 500 }))
    const error = (await getHealth().catch((e: unknown) => e)) as ApiError
    expect(error.status).toBe(0)
    expect(error.code).toBe('api_unreachable')
    expect(error.isNetwork).toBe(true)
  })

  it('maps fetch rejections to network errors', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }),
    )
    const error = (await getHealth().catch((e: unknown) => e)) as ApiError
    expect(error.status).toBe(0)
    expect(error.code).toBe('network_error')
    expect(error.isNetwork).toBe(true)
  })

  it('maps a 200 response with invalid JSON to invalid_response', async () => {
    mockFetch(() => new Response('not json', { status: 200 }))
    const error = (await getHealth().catch((e: unknown) => e)) as ApiError
    expect(error.code).toBe('invalid_response')
  })

  it('rejects an already-aborted signal without calling fetch', async () => {
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)
    const controller = new AbortController()
    controller.abort()
    const error = (await getHealth(controller.signal).catch((e: unknown) => e)) as ApiError
    expect(error.code).toBe('aborted')
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
