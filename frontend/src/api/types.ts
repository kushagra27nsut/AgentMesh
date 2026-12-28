/**
 * TypeScript mirrors of the AgentMesh backend response schemas
 * (backend/app/schemas.py) plus the read-only demo/attack evidence shapes.
 *
 * These types describe data; they never grant capabilities. All mutations go
 * through the existing operator endpoints with the operator bearer token.
 */

export type Permission = 'work:read' | 'work:write' | 'review:write' | 'discover'
export type AgentStatus = 'active' | 'suspended'
export type TaskStatus =
  | 'blocked'
  | 'open'
  | 'assigned'
  | 'in_progress'
  | 'awaiting_acceptance'
  | 'completed'
  | 'cancelled'
export type AssignmentRole = 'scout' | 'scribe' | 'auditor'
export type AssignmentStatus = 'assigned' | 'in_progress' | 'completed' | 'failed' | 'cancelled'
export type ArtifactType = 'research' | 'synthesis' | 'verification'
export type ArtifactStatus = 'accepted' | 'rejected'

export const ALL_PERMISSIONS: readonly Permission[] = [
  'discover',
  'work:read',
  'work:write',
  'review:write',
]

export const ROLE_ORDER: Record<AssignmentRole, number> = {
  scout: 0,
  scribe: 1,
  auditor: 2,
}

export const ROLE_CAPABILITY: Record<AssignmentRole, string> = {
  scout: 'research',
  scribe: 'synthesis',
  auditor: 'verification',
}

export const ROLE_ARTIFACT: Record<AssignmentRole, ArtifactType> = {
  scout: 'research',
  scribe: 'synthesis',
  auditor: 'verification',
}

export const ARTIFACT_ROLE: Record<ArtifactType, AssignmentRole> = {
  research: 'scout',
  synthesis: 'scribe',
  verification: 'auditor',
}

// ---------------------------------------------------------------------------
// Public + operator endpoints
// ---------------------------------------------------------------------------

export interface HealthResponse {
  status: 'ok'
}

export interface SystemStatus {
  estop_active: boolean
  estop_reason: string | null
  estop_at: string | null
  server_time: string
}

export interface Owner {
  id: string
  display_name: string
  contact: string | null
  created_at: string
}

export interface Reputation {
  bootstrap_trust_score: number
  successes: number
  failures: number
  outcome_score: number
  review_count: number
  review_weight: number
  review_score: number | null
  review_confidence: number
  review_adjustment: number
}

export interface Agent {
  id: string
  owner_id: string
  name: string
  description: string
  public_key: string
  key_fingerprint: string
  capabilities: string[]
  permissions: string[]
  trust_score: number
  bootstrap_trust_score: number
  reputation: Reputation
  status: AgentStatus
  online: boolean
  last_seen_at: string | null
  created_at: string
  updated_at: string
}

/** PATCH /api/v1/agents/{id} body (only supplied fields are sent). */
export interface AgentUpdatePayload {
  status?: AgentStatus
  permissions?: Permission[]
}

export interface CandidateFactor {
  name: string
  value: number
  weight: number
  contribution: number
  description: string
}

export interface RankedCandidate {
  rank: number
  agent_id: string
  name: string
  score: number
  trust_score: number
  online: boolean
  available: boolean
  heartbeat_age_seconds: number
  factors: CandidateFactor[]
  reasons: string[]
}

export interface ExcludedAgent {
  agent_id: string
  name: string
  exclusion_reasons: string[]
}

export interface RoleCandidateReport {
  role: AssignmentRole
  capability: string
  candidates: RankedCandidate[]
  excluded: ExcludedAgent[]
  selected_agent_id: string | null
}

export interface AssignmentReport {
  attempted_at: string
  min_trust_score: number
  required_permissions: string[]
  roles: RoleCandidateReport[]
  feasible: boolean
  unfilled_roles: string[]
  summary: string
}

export interface TaskAssignment {
  id: string
  task_id: string
  role: AssignmentRole
  required_capability: string
  agent_id: string
  agent_name: string
  status: AssignmentStatus
  match_score: number
  match_factors: CandidateFactor[]
  is_understudy: boolean
  assigned_at: string
  started_at: string | null
  completed_at: string | null
  updated_at: string
  status_reason: string | null
}

export interface Task {
  id: string
  title: string
  description: string
  template: string
  status: TaskStatus
  min_trust_score: number
  auto_assign: boolean
  depends_on: string[]
  blocked_by: string[]
  assignments: TaskAssignment[]
  assignment_report: AssignmentReport | null
  created_at: string
  updated_at: string
  completed_at: string | null
}

export interface ValidationCheck {
  name: string
  passed: boolean
  message: string
}

export interface Validation {
  validator: string
  valid: boolean
  checks: ValidationCheck[]
  errors: string[]
  evidence: Record<string, unknown>
}

export interface Artifact {
  id: string
  task_id: string
  assignment_id: string
  agent_id: string
  role: AssignmentRole
  artifact_type: ArtifactType
  status: ArtifactStatus
  sha256: string
  hash_valid: boolean
  content: Record<string, unknown>
  references: Record<string, unknown> | null
  validation: Validation
  rejected_by: string | null
  rejection_reason: string | null
  submitted_at: string
  validated_at: string
}

export interface Review {
  id: string
  task_id?: string
  reviewer_agent_id: string
  reviewer_name: string
  reviewee_agent_id: string
  reviewee_name: string
  rating: number
  comment: string | null
  weight: number
  created_at: string
}

// ---------------------------------------------------------------------------
// Audit
// ---------------------------------------------------------------------------

export interface AuditEntry {
  id: number
  ts: string
  actor_type: string
  actor_id: string
  action: string
  entity_type: string | null
  entity_id: string | null
  task_id: string | null
  data: Record<string, unknown>
  prev_hash: string
  entry_hash: string
}

/** Static evidence snapshots sometimes omit hash/entity fields. */
export interface AuditEntryLike {
  id?: number
  ts?: string
  actor_type?: string
  actor_id?: string
  action?: string
  entity_type?: string | null
  entity_id?: string | null
  task_id?: string | null
  data?: Record<string, unknown>
  prev_hash?: string
  entry_hash?: string
}

export interface AuditListResponse {
  items: AuditEntry[]
  next_after_id: number
}

export interface AuditVerify {
  valid: boolean
  checked: number
  first_bad_id: number | null
  reason: string | null
}

export interface AuditQuery {
  afterId?: number
  limit?: number
  action?: string
  taskId?: string
}

// ---------------------------------------------------------------------------
// Error envelope
// ---------------------------------------------------------------------------

export interface ValidationIssue {
  loc?: Array<string | number>
  msg?: string
  type?: string
}

export interface ApiErrorEnvelope {
  error?: {
    code?: string
    message?: string
    details?: unknown
  }
}

// ---------------------------------------------------------------------------
// Static evidence (served read-only from /evidence/*)
// ---------------------------------------------------------------------------

export interface EvidenceFileRecord {
  name: string
  available: boolean
  size_bytes: number | null
  modified_at: string | null
  url: string
}

export interface EvidenceGroup {
  source: string
  files: EvidenceFileRecord[]
}

export interface EvidenceManifest {
  generated_at: string
  policy: string
  groups: {
    demo: EvidenceGroup
    attacks: EvidenceGroup
  }
}

export interface ProvenanceCheck {
  name: string
  passed: boolean
  detail: string
}

export interface WorkerCandidate {
  agent_id: string
  name: string
  rank?: number
  score?: number
  trust_score?: number
}

export interface WorkerExcluded {
  agent_id: string
  name: string
  reasons: string[]
}

export interface RematchAssignment {
  assignment_id: string
  role: AssignmentRole
  agent_id: string
  is_understudy: boolean
}

export interface RematchSummary {
  attempted: boolean
  feasible: boolean | null
  assignments: RematchAssignment[]
  unfilled_roles: string[]
  summary: string | null
}

export interface WorkerEvent {
  event: string
  agent?: string
  agent_id?: string
  role?: string
  task_id?: string
  capability?: string
  considered?: number
  eligible?: number
  candidates?: WorkerCandidate[]
  excluded?: WorkerExcluded[]
  artifact_type?: string
  artifact_id?: string
  validator?: string
  errors?: string[]
  reason?: string | null
  is_understudy?: boolean
  rematch?: RematchSummary
  task_status?: string
  [key: string]: unknown
}

export interface VerifiedBriefEvidence {
  demo: string
  generated_at: string
  accept_reason: string
  task: Task
  task_created: Task
  agents: Agent[]
  agents_before_reviews: Agent[]
  artifacts: Artifact[]
  reviews: Review[]
  audit: {
    task_entries: AuditEntry[]
    verify: AuditVerify
  }
  provenance_checks: ProvenanceCheck[]
  workers: {
    events: WorkerEvent[]
    rounds: unknown[]
  }
  sources: Array<Record<string, unknown>>
  seed_agents: Array<Record<string, unknown>>
  server: {
    base_url: string
    database: string
    mode: string
    server_log: string
  }
}

export interface AttackCheck {
  name: string
  passed: boolean
  detail?: string
}

export interface AttackObservedResponse {
  status?: number
  error?: {
    code?: string
    message?: string
    details?: unknown
  }
  body?: Record<string, unknown>
  [key: string]: unknown
}

export interface AttackCase {
  id: string
  title: string
  description?: string
  passed: boolean
  request?: Record<string, unknown>
  expected?: Record<string, unknown> | null
  observed_response?: AttackObservedResponse
  audit?: {
    actions?: string[]
    entries?: AuditEntryLike[]
    [key: string]: unknown
  }
  checks?: AttackCheck[]
  state_changed?: boolean | null
  state_before?: unknown
  state_after?: unknown
  audit_actions?: string[]
  review_id?: string
  weight?: number
  trust_changes?: unknown
  [key: string]: unknown
}

export interface TrustChange {
  case_id: string
  agent_id: string
  before_trust: number
  after_trust: number
  case_weight?: number
  after_reputation?: Reputation
}

export interface SuiteAuditEvidence {
  verify?: AuditVerify
  actions?: string[]
  post_completion_actions?: Record<string, number>
  post_baseline_actions?: Record<string, number>
  task_audit_actions?: Record<string, number>
  task_audit_entries?: AuditEntryLike[]
  post_completion_entries?: AuditEntryLike[]
  post_baseline_entries?: AuditEntryLike[]
  [key: string]: unknown
}

export interface AgentTrustState {
  trust_score: number
  bootstrap_trust_score?: number
  reputation?: Reputation
  agent_id?: string
  slug?: string
  name?: string
  [key: string]: unknown
}

export interface BadWorkRecovery {
  understudy_agent_id?: string
  accepted_synthesis_artifact_id?: string
  accepted_verification_artifact_id?: string
  primary_owner_id?: string
  understudy_owner_id?: string
  worker_events?: Record<string, WorkerEvent[]>
  state_mid_recovery?: {
    agents?: Record<string, AgentTrustState>
    artifacts?: Array<Record<string, unknown>>
    assignments?: Array<Record<string, unknown>>
    task_status?: string
    [key: string]: unknown
  }
  state_final?: {
    agents?: Record<string, AgentTrustState>
    artifacts?: Array<Record<string, unknown>>
    assignments?: Array<Record<string, unknown>>
    task_status?: string
    [key: string]: unknown
  }
  [key: string]: unknown
}

export interface BadWorkFinalAgent extends AgentTrustState {
  agent_id: string
  slug: string
}

export interface AttackSuite {
  id: string
  title: string
  description?: string
  passed: boolean
  execution_order?: number
  checks: AttackCheck[]
  attacks?: AttackCase[]
  attack?: AttackCase
  audit_evidence?: SuiteAuditEvidence
  recovery?: BadWorkRecovery
  trust_changes?: TrustChange[]
  final_trust?: Record<string, Agent>
  setup?: {
    agents?: Array<{
      agent_id: string
      name: string
      slug: string
      owner_id?: string
      bootstrap_trust_score?: number
      capabilities?: string[]
      [key: string]: unknown
    }>
    initial_trust?: Record<string, number>
    task_title?: string
    task_id?: string
    task_status_final?: string
    [key: string]: unknown
  }
  state_evidence?: {
    final_agents?: Record<string, BadWorkFinalAgent>
    final_artifacts?: Array<Record<string, unknown>>
    final_reviews?: unknown[]
    [key: string]: unknown
  }
  [key: string]: unknown
}

export interface AttacksReport {
  attacks: string
  generated_at: string
  suite_order: string[]
  suites: AttackSuite[]
  summary: {
    passed: boolean
    suites_passed: number
    suites_total: number
    cases_passed: number
    cases_total: number
    suite_checks_passed: number
    suite_checks_total: number
    failed_checks: string[]
  }
  final_audit_verify: AuditVerify
  known_limitations: string[]
  server?: {
    mode?: string
    base_url?: string
    isolation?: string
    [key: string]: unknown
  }
  [key: string]: unknown
}
