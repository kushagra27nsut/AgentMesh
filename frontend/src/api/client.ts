/**
 * Typed client for the existing AgentMesh operator/public API.
 *
 * The browser only calls same-origin `/api/v1/*` (proxied by Vite to the
 * FastAPI backend) and read-only static evidence at `/evidence/*`.
 * The operator bearer token is supplied per request from sessionStorage and
 * is never embedded in the bundle, a URL or a log line.
 */

import type {
  Agent,
  AgentUpdatePayload,
  ApiErrorEnvelope,
  Artifact,
  AttacksReport,
  AuditListResponse,
  AuditQuery,
  AuditVerify,
  EvidenceManifest,
  HealthResponse,
  Owner,
  Review,
  SystemStatus,
  Task,
  ValidationIssue,
  VerifiedBriefEvidence,
} from './types'

export const API_PREFIX = '/api/v1'
const DEFAULT_TIMEOUT_MS = 15_000

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown

  constructor(status: number, code: string, message: string, details: unknown = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }

  get isNetwork(): boolean {
    return this.status === 0
  }

  get isAuth(): boolean {
    return this.status === 401
  }

  get isConflict(): boolean {
    return this.status === 409
  }

  get isEstopBlocked(): boolean {
    return this.status === 423 || this.code === 'emergency_stop_active'
  }

  /** Field-level messages for FastAPI 422 validation_error responses. */
  get validationIssues(): ValidationIssue[] {
    if (this.code !== 'validation_error' || !Array.isArray(this.details)) return []
    return this.details.filter(
      (item): item is ValidationIssue => typeof item === 'object' && item !== null,
    )
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH'
  token?: string | null
  body?: unknown
  signal?: AbortSignal
  timeoutMs?: number
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseErrorEnvelope(payload: unknown): { code: string; message: string; details: unknown } {
  if (isRecord(payload)) {
    const envelope = payload as ApiErrorEnvelope
    if (isRecord(envelope.error)) {
      const code = typeof envelope.error.code === 'string' ? envelope.error.code : 'request_failed'
      const message =
        typeof envelope.error.message === 'string' ? envelope.error.message : 'Request failed.'
      return { code, message, details: envelope.error.details ?? null }
    }
  }
  return { code: 'request_failed', message: 'Request failed.', details: null }
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', token, body, signal, timeoutMs = DEFAULT_TIMEOUT_MS } = options

  const controller = new AbortController()
  let timedOut = false
  const onExternalAbort = () => controller.abort()
  if (signal) {
    if (signal.aborted) {
      throw new ApiError(0, 'aborted', 'Request was cancelled.')
    }
    signal.addEventListener('abort', onExternalAbort, { once: true })
  }
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, timeoutMs)

  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (token) headers.Authorization = `Bearer ${token}`

  let response: Response
  try {
    response = await fetch(`${API_PREFIX}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      cache: 'no-store',
    })
  } catch (error) {
    if (timedOut) {
      throw new ApiError(0, 'timeout', 'The AgentMesh API did not respond in time.')
    }
    if (signal?.aborted) {
      throw new ApiError(0, 'aborted', 'Request was cancelled.')
    }
    const detail = error instanceof Error ? error.message : 'network error'
    throw new ApiError(
      0,
      'network_error',
      `Cannot reach the AgentMesh API (${detail}). Is the backend server running and proxied at /api?`,
    )
  } finally {
    window.clearTimeout(timer)
    signal?.removeEventListener('abort', onExternalAbort)
  }

  const rawText = await response.text()
  let parsed: unknown = null
  if (rawText) {
    try {
      parsed = JSON.parse(rawText)
    } catch {
      parsed = null
    }
  }

  if (!response.ok) {
    if (parsed === null) {
      // Typical when the Vite proxy cannot connect to the backend (HTTP 500
      // with an empty or plain-text body).
      throw new ApiError(
        0,
        'api_unreachable',
        `The AgentMesh API did not answer (HTTP ${response.status}). Start the backend on the configured API URL and retry.`,
      )
    }
    const { code, message, details } = parseErrorEnvelope(parsed)
    throw new ApiError(response.status, code, message, details)
  }

  if (parsed === null) {
    throw new ApiError(
      response.status,
      'invalid_response',
      'The AgentMesh API returned a response that was not valid JSON.',
    )
  }
  return parsed as T
}

// ---------------------------------------------------------------------------
// Public endpoints
// ---------------------------------------------------------------------------

export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return apiRequest<HealthResponse>('/health', { signal, timeoutMs: 8_000 })
}

export function getSystemStatus(signal?: AbortSignal): Promise<SystemStatus> {
  return apiRequest<SystemStatus>('/system/status', { signal, timeoutMs: 8_000 })
}

// ---------------------------------------------------------------------------
// Operator endpoints
// ---------------------------------------------------------------------------

export function activateEstop(token: string, reason: string): Promise<SystemStatus> {
  return apiRequest<SystemStatus>('/system/estop', {
    method: 'POST',
    token,
    body: { reason },
  })
}

export function resumeEstop(token: string, reason?: string): Promise<SystemStatus> {
  const trimmed = reason?.trim()
  return apiRequest<SystemStatus>('/system/estop/resume', {
    method: 'POST',
    token,
    body: trimmed ? { reason: trimmed } : {},
  })
}

export function listOwners(token: string, signal?: AbortSignal): Promise<Owner[]> {
  return apiRequest<Owner[]>('/owners', { token, signal })
}

export function listAgents(token: string, signal?: AbortSignal): Promise<Agent[]> {
  return apiRequest<Agent[]>('/agents', { token, signal })
}

export function updateAgent(
  token: string,
  agentId: string,
  payload: AgentUpdatePayload,
): Promise<Agent> {
  return apiRequest<Agent>(`/agents/${encodeURIComponent(agentId)}`, {
    method: 'PATCH',
    token,
    body: payload,
  })
}

export function listTasks(token: string, signal?: AbortSignal): Promise<Task[]> {
  return apiRequest<Task[]>('/tasks', { token, signal })
}

export function getTask(token: string, taskId: string, signal?: AbortSignal): Promise<Task> {
  return apiRequest<Task>(`/tasks/${encodeURIComponent(taskId)}`, { token, signal })
}

export function cancelTask(token: string, taskId: string, reason?: string): Promise<Task> {
  const trimmed = reason?.trim()
  return apiRequest<Task>(`/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
    token,
    body: trimmed ? { reason: trimmed } : {},
  })
}

export function listTaskArtifacts(
  token: string,
  taskId: string,
  signal?: AbortSignal,
): Promise<Artifact[]> {
  return apiRequest<Artifact[]>(`/tasks/${encodeURIComponent(taskId)}/artifacts`, { token, signal })
}

export function listTaskReviews(
  token: string,
  taskId: string,
  signal?: AbortSignal,
): Promise<Review[]> {
  return apiRequest<Review[]>(`/tasks/${encodeURIComponent(taskId)}/reviews`, { token, signal })
}

function auditQueryString(query: AuditQuery): string {
  const params = new URLSearchParams()
  if (query.afterId !== undefined && query.afterId > 0) params.set('after_id', String(query.afterId))
  if (query.limit !== undefined) params.set('limit', String(query.limit))
  if (query.action) params.set('action', query.action)
  if (query.taskId) params.set('task_id', query.taskId)
  const encoded = params.toString()
  return encoded ? `?${encoded}` : ''
}

export function listAudit(
  token: string,
  query: AuditQuery = {},
  signal?: AbortSignal,
): Promise<AuditListResponse> {
  return apiRequest<AuditListResponse>(`/audit${auditQueryString(query)}`, { token, signal })
}

export function verifyAudit(token: string, signal?: AbortSignal): Promise<AuditVerify> {
  return apiRequest<AuditVerify>('/audit/verify', { token, signal })
}

// ---------------------------------------------------------------------------
// Static evidence (read-only snapshots, never live API data)
// ---------------------------------------------------------------------------

async function fetchEvidenceJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, { signal, cache: 'no-store' })
  } catch {
    throw new ApiError(
      0,
      'evidence_unreachable',
      'Cannot load the static evidence file from the frontend server.',
    )
  }
  if (!response.ok) {
    throw new ApiError(
      response.status,
      'evidence_unavailable',
      `Static evidence file is not available (${url}).`,
    )
  }
  try {
    return (await response.json()) as T
  } catch {
    throw new ApiError(
      response.status,
      'evidence_corrupt',
      'The static evidence file could not be parsed as JSON.',
    )
  }
}

export function getEvidenceManifest(signal?: AbortSignal): Promise<EvidenceManifest> {
  return fetchEvidenceJson<EvidenceManifest>('/evidence/manifest.json', signal)
}

export function getDemoEvidence(signal?: AbortSignal): Promise<VerifiedBriefEvidence> {
  return fetchEvidenceJson<VerifiedBriefEvidence>('/evidence/demo/verified_brief.json', signal)
}

export function getAttackEvidence(signal?: AbortSignal): Promise<AttacksReport> {
  return fetchEvidenceJson<AttacksReport>('/evidence/attacks/attacks_report.json', signal)
}
