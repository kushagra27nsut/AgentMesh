import { useMemo, useState } from 'react'

import { listAudit, verifyAudit } from '../api/client'
import {
  KNOWN_AUDIT_ACTIONS,
  describeError,
  formatClock,
  formatDateTime,
  formatRelative,
} from '../api/format'
import type { AuditEntry, AuditVerify, Task } from '../api/types'
import { RequireOperator } from '../components/AuthGate'
import { AuditEntryList } from '../components/AuditEntryView'
import { Badge, Card, EmptyState, ErrorPanel, LoadingPanel, PageHeader } from '../components/ui'
import { useAsyncResource } from '../hooks/useAsyncResource'
import { useLive } from '../state/live'

const PAGE_SIZE = 200
const MAX_PAGES = 25

interface AuditLoadResult {
  items: AuditEntry[]
  reachedEnd: boolean
  nextAfterId: number
  key: string
}

function auditKey(action: string, taskId: string, pages: number): string {
  return `${action}|${taskId}|${pages}`
}

async function loadAuditPages(
  token: string,
  action: string,
  taskId: string,
  pages: number,
  signal: AbortSignal,
): Promise<AuditLoadResult> {
  const items: AuditEntry[] = []
  let afterId = 0
  let reachedEnd = false
  let nextAfterId = 0

  for (let page = 0; page < pages; page += 1) {
    const response = await listAudit(
      token,
      {
        afterId,
        limit: PAGE_SIZE,
        action: action || undefined,
        taskId: taskId || undefined,
      },
      signal,
    )
    items.push(...response.items)
    nextAfterId = response.next_after_id
    if (response.items.length < PAGE_SIZE || response.next_after_id === afterId) {
      reachedEnd = true
      break
    }
    afterId = response.next_after_id
  }

  return { items, reachedEnd, nextAfterId, key: auditKey(action, taskId, pages) }
}

function AuditContent() {
  const live = useLive()
  const token = live.effectiveToken ?? ''
  const tasks: Task[] = useMemo(() => live.tasks ?? [], [live.tasks])
  const agents = useMemo(() => live.agents ?? [], [live.agents])

  const [actionFilter, setActionFilter] = useState('')
  const [taskFilter, setTaskFilter] = useState('')
  const [search, setSearch] = useState('')
  const [pages, setPages] = useState(1)
  const [newestFirst, setNewestFirst] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [manualVerify, setManualVerify] = useState<{ result: AuditVerify; at: number } | null>(null)
  const [verifyError, setVerifyError] = useState<unknown>(null)

  const currentKey = auditKey(actionFilter, taskFilter, pages)
  const resource = useAsyncResource<AuditLoadResult>(
    (signal) => loadAuditPages(token, actionFilter, taskFilter, pages, signal),
    [token, live.tick, actionFilter, taskFilter, pages],
  )

  const agentNames = useMemo(() => new Map(agents.map((agent) => [agent.id, agent.name])), [agents])
  const data = resource.data && resource.data.key === currentKey ? resource.data : null

  const actionOptions = useMemo(() => {
    const set = new Set<string>(KNOWN_AUDIT_ACTIONS)
    for (const entry of data?.items ?? []) set.add(entry.action)
    return [...set].sort()
  }, [data])

  const filteredEntries = useMemo(() => {
    if (!data) return []
    const needle = search.trim().toLowerCase()
    const list = needle
      ? data.items.filter((entry) =>
          [
            entry.action,
            entry.actor_type,
            entry.actor_id,
            agentNames.get(entry.actor_id) ?? '',
            entry.entity_type ?? '',
            entry.entity_id ?? '',
            entry.task_id ?? '',
            entry.ts,
            JSON.stringify(entry.data),
          ]
            .join(' ')
            .toLowerCase()
            .includes(needle),
        )
      : data.items
    return newestFirst ? [...list].reverse() : list
  }, [agentNames, data, newestFirst, search])

  const verifyResult = manualVerify?.result ?? live.auditVerify
  const verifyCheckedAt = manualVerify?.at ?? live.lastUpdated

  const verifyNow = async () => {
    setVerifying(true)
    setVerifyError(null)
    try {
      const result = await verifyAudit(token)
      setManualVerify({ result, at: Date.now() })
    } catch (error) {
      setVerifyError(error)
    } finally {
      setVerifying(false)
    }
  }

  const resetFilters = () => {
    setActionFilter('')
    setTaskFilter('')
    setSearch('')
    setPages(1)
  }

  const filtersActive = actionFilter !== '' || taskFilter !== '' || search.trim() !== ''

  return (
    <>
      <PageHeader
        eyebrow="Live network"
        title="Audit Log"
        description="Chronological, hash-chained record of every operator and agent action. Each entry stores the previous hash and its own entry hash; the backend recomputes the whole chain to verify integrity."
        actions={
          <a className="btn btn-secondary btn-sm" href="#/oversight">
            Open Human Oversight
          </a>
        }
      />

      <Card
        className={`verify-card ${verifyResult ? (verifyResult.valid ? 'verify-ok' : 'verify-bad') : ''}`.trim()}
        title="Audit-chain verification status"
        subtitle="Reported by GET /api/v1/audit/verify — recomputed server-side over the full hash chain, not inferred from the entries shown below."
        actions={
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void verifyNow()} disabled={verifying}>
            {verifying ? 'Verifying…' : 'Verify chain now'}
          </button>
        }
      >
        {verifyResult ? (
          <div className="verify-body">
            <div className="verify-status">
              <Badge tone={verifyResult.valid ? 'green' : 'red'} className="badge-strong badge-lg">
                {verifyResult.valid ? 'CHAIN VALID' : 'CHAIN INVALID'}
              </Badge>
              <div className="verify-facts">
                <span>
                  <strong>{verifyResult.checked}</strong> entries hash-verified
                </span>
                {verifyCheckedAt && (
                  <span className="muted">
                    checked {formatClock(new Date(verifyCheckedAt).toISOString())}
                    {manualVerify ? ' (manual verify)' : ' (auto refresh)'}
                  </span>
                )}
              </div>
            </div>
            {!verifyResult.valid && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">Tamper evidence detected</div>
                  <div className="notice-text">
                    First bad entry: <code>#{verifyResult.first_bad_id ?? 'unknown'}</code>
                    {verifyResult.reason ? ` — ${verifyResult.reason}` : ''}. Do not trust entries from
                    that point onward until investigated.
                  </div>
                </div>
              </div>
            )}
            {verifyError !== null && (
              <div className="notice notice-danger" role="alert">
                <div className="notice-body">
                  <div className="notice-title">Manual verification failed</div>
                  <div className="notice-text">{describeError(verifyError).message}</div>
                </div>
              </div>
            )}
            <p className="muted small">
              Verification is performed automatically after every live refresh (about every 5
              seconds) and whenever an oversight action completes.
            </p>
          </div>
        ) : (
          <p className="muted">Waiting for the first verification result…</p>
        )}
      </Card>

      <Card title="Filter events" subtitle="Action and task filters are applied server-side; free-text search scans the loaded entries including their JSON payloads.">
        <div className="audit-filter-grid">
          <label className="field" htmlFor="audit-action">
            <span className="field-label">Action</span>
            <select
              id="audit-action"
              className="select mono"
              value={actionFilter}
              onChange={(event) => {
                setActionFilter(event.target.value)
                setPages(1)
              }}
            >
              <option value="">All actions</option>
              {actionOptions.map((action) => (
                <option key={action} value={action}>
                  {action}
                </option>
              ))}
            </select>
          </label>

          <label className="field" htmlFor="audit-task">
            <span className="field-label">Task scope</span>
            <select
              id="audit-task"
              className="select"
              value={taskFilter}
              onChange={(event) => {
                setTaskFilter(event.target.value)
                setPages(1)
              }}
            >
              <option value="">All tasks (and entries without a task scope)</option>
              {tasks.map((task) => (
                <option key={task.id} value={task.id}>
                  {task.title} — {task.status}
                </option>
              ))}
            </select>
          </label>

          <label className="field field-grow" htmlFor="audit-search">
            <span className="field-label">Search loaded entries</span>
            <input
              id="audit-search"
              type="search"
              className="input"
              placeholder="actor, entity, reason, weight, payload text…"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>

          <div className="audit-filter-actions">
            <button type="button" className="btn btn-secondary btn-sm" onClick={resetFilters} disabled={!filtersActive}>
              Clear filters
            </button>
          </div>
        </div>
      </Card>

      <Card
        title="Events"
        subtitle="Each row shows the entry ID, timestamp, action, actor, entity, task scope and a summary of the payload. Expand a row for the full JSON data and chain hashes."
        actions={
          <div className="badge-row">
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setNewestFirst((value) => !value)}
              aria-pressed={newestFirst}
            >
              {newestFirst ? 'Order: newest → oldest' : 'Order: oldest → newest (chronological)'}
            </button>
          </div>
        }
      >
        {resource.error !== null && !data ? (
          <ErrorPanel title="Could not load audit entries" error={resource.error} onRetry={resource.reload} />
        ) : !data ? (
          <LoadingPanel label="Loading audit entries…" />
        ) : (
          <>
            <div className="audit-list-meta" role="status">
              <span>
                Showing <strong>{filteredEntries.length}</strong> of {data.items.length} loaded
                {filtersActive ? ' (after filters)' : ''}
                {data.reachedEnd ? ' · reached the end of the log' : ` · more entries exist beyond these ${data.items.length}`}
              </span>
              {resource.error !== null && (
                <span className="text-amber">
                  Refresh failed ({describeError(resource.error).message}); showing previously loaded entries.
                </span>
              )}
            </div>

            {filteredEntries.length === 0 ? (
              <EmptyState title={data.items.length === 0 && !filtersActive ? 'No audit entries recorded yet' : 'No audit entries match these filters'}>
                {data.items.length === 0 && !filtersActive ? (
                  'Actions performed against the API will appear here in order.'
                ) : (
                  <>
                    Try clearing the filters or{' '}
                    <button type="button" className="link-button" onClick={resetFilters}>
                      show all loaded entries
                    </button>
                    .
                  </>
                )}
              </EmptyState>
            ) : (
              <AuditEntryList entries={filteredEntries} agentNames={agentNames} />
            )}

            <div className="audit-list-foot">
              <span className="muted small">
                Loaded {data.items.length} entr{data.items.length === 1 ? 'y' : 'ies'} in pages of{' '}
                {PAGE_SIZE}
                {data.items.length > 0
                  ? ` · IDs #${data.items[0].id}–#${data.items[data.items.length - 1].id}`
                  : ''}
                {live.lastUpdated ? ` · refreshed ${formatRelative(new Date(live.lastUpdated).toISOString())}` : ''}
              </span>
              {!data.reachedEnd && pages < MAX_PAGES && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => setPages((value) => value + 1)}
                >
                  Load more entries (page {pages + 1})
                </button>
              )}
              {!data.reachedEnd && pages >= MAX_PAGES && (
                <span className="muted small">
                  Page limit reached ({MAX_PAGES * PAGE_SIZE} entries). Narrow the filters to inspect
                  newer events.
                </span>
              )}
            </div>
          </>
        )}
      </Card>

      <p className="muted small">
        Task scope: entries with a <code>task_id</code> link to the Task Explorer. Entries such as{' '}
        <code>agent.registered</code>, <code>review.created</code> or <code>system.estop_*</code> are
        system/agent-scoped and may have no task. Timestamps are shown in your local timezone (
        {formatDateTime(live.status?.server_time ?? null)} server clock at last status poll).
      </p>
    </>
  )
}

export function AuditPage() {
  return <RequireOperator pageName="Audit Log">{() => <AuditContent />}</RequireOperator>
}
