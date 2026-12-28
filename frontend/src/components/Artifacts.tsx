import type { ReactNode } from 'react'

import {
  ARTIFACT_TYPE_LABEL,
  ROLE_LABEL,
  compactValue,
  formatDateTime,
  shortId,
} from '../api/format'
import type { Artifact } from '../api/types'
import { Badge, JsonView, KeyValueList, type KeyValueItem } from './ui'

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.map((item) => (typeof item === 'string' ? item : compactValue(item)))
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

/** Human-readable rendering of the submitted work content by artifact type. */
export function ArtifactContentPreview({ artifact }: { artifact: Artifact }) {
  const content = artifact.content
  const blocks: ReactNode[] = []

  const summary = typeof content.summary === 'string' ? content.summary : null
  if (summary) blocks.push(<p key="summary" className="artifact-summary">{summary}</p>)

  if (artifact.artifact_type === 'research') {
    const findings = asStringList(content.findings)
    if (findings.length > 0) {
      blocks.push(
        <div key="findings" className="content-subblock">
          <h5>Findings ({findings.length})</h5>
          <ol className="plain-list">
            {findings.map((finding, index) => (
              <li key={index}>{finding}</li>
            ))}
          </ol>
        </div>,
      )
    }
    const sources = asStringList(content.sources)
    if (sources.length > 0) {
      blocks.push(
        <div key="sources" className="content-subblock">
          <h5>Sources ({sources.length})</h5>
          <ul className="plain-list source-list">
            {sources.map((source, index) => (
              <li key={index}>{source}</li>
            ))}
          </ul>
        </div>,
      )
    }
  }

  if (artifact.artifact_type === 'synthesis') {
    const sourceIds = asStringList(content.source_ids)
    if (sourceIds.length > 0) {
      blocks.push(
        <div key="source-ids" className="chip-row">
          {sourceIds.map((id) => (
            <Badge key={id} tone="teal">
              {id}
            </Badge>
          ))}
        </div>,
      )
    }
    const sections = Array.isArray(content.sections) ? content.sections : []
    const sectionNodes: ReactNode[] = []
    sections.forEach((section, index) => {
      const record = asRecord(section)
      if (!record) return
      sectionNodes.push(
        <div key={index} className="synthesis-section">
          <h5>{typeof record.heading === 'string' ? record.heading : `Section ${index + 1}`}</h5>
          <p>{typeof record.body === 'string' ? record.body : compactValue(record.body)}</p>
        </div>,
      )
    })
    if (sectionNodes.length > 0) {
      blocks.push(
        <div key="sections" className="content-subblock">
          <h5>Sections ({sectionNodes.length})</h5>
          {sectionNodes}
        </div>,
      )
    }
    const quotations = asRecord(content.source_quotations)
    if (quotations && Object.keys(quotations).length > 0) {
      blocks.push(
        <div key="quotations" className="content-subblock">
          <h5>Preserved source quotations</h5>
          <dl className="quote-list">
            {Object.entries(quotations).map(([sourceId, quote]) => (
              <div key={sourceId}>
                <dt>{sourceId}</dt>
                <dd>“{compactValue(quote)}”</dd>
              </div>
            ))}
          </dl>
        </div>,
      )
    }
    const citations = asStringList(content.citations)
    if (citations.length > 0) {
      blocks.push(
        <div key="citations" className="content-subblock">
          <h5>Citations attached to this synthesis ({citations.length})</h5>
          <ul className="plain-list source-list">
            {citations.map((citation, index) => (
              <li key={index}>{citation}</li>
            ))}
          </ul>
        </div>,
      )
    }
  }

  if (artifact.artifact_type === 'verification') {
    const checks = Array.isArray(content.checks) ? content.checks : []
    if (checks.length > 0) {
      blocks.push(
        <div key="verification-checks" className="content-subblock">
          <h5>Verification checks reported by the Auditor ({checks.length})</h5>
          <ul className="plain-list">
            {checks.map((check, index) => {
              const record = asRecord(check)
              if (!record) {
                return <li key={index}>{compactValue(check)}</li>
              }
              const passed = record.passed !== false
              return (
                <li key={index} className="verification-check">
                  <Badge tone={passed ? 'green' : 'red'}>{passed ? 'PASS' : 'FAIL'}</Badge>{' '}
                  <strong>{compactValue(record.name)}</strong> — {compactValue(record.detail)}
                </li>
              )
            })}
          </ul>
        </div>,
      )
    }
  }

  if (blocks.length === 0) {
    return <p className="muted-text">No readable preview for this content shape; inspect the JSON below.</p>
  }
  return <div className="artifact-preview">{blocks}</div>
}

/**
 * Full artifact panel with acceptance status, rejection evidence, validation
 * checks/evidence, content preview and the raw API record. Shared by the live
 * Task Explorer and the static demo evidence page.
 */
export function ArtifactCard({
  artifact,
  agentName,
  understudy = false,
}: {
  artifact: Artifact
  agentName?: string
  understudy?: boolean
}) {
  const accepted = artifact.status === 'accepted'
  const evidenceItems: KeyValueItem[] = Object.entries(artifact.validation.evidence ?? {}).map(
    ([key, value]) => ({
      label: <code>{key}</code>,
      value: compactValue(value),
      mono: true,
    }),
  )
  const referenceItems: KeyValueItem[] = artifact.references
    ? Object.entries(artifact.references).map(([key, value]) => ({
        label: <code>{key}</code>,
        value: compactValue(value),
        mono: true,
      }))
    : []

  return (
    <article
      id={`artifact-${artifact.id}`}
      className={`artifact-card ${accepted ? 'artifact-accepted' : 'artifact-rejected'}`}
    >
      <header className="artifact-head">
        <div>
          <div className="badge-row">
            <Badge tone={accepted ? 'green' : 'red'} className="badge-strong">
              {accepted ? 'ACCEPTED' : 'REJECTED'}
            </Badge>
            <Badge tone="blue">{ARTIFACT_TYPE_LABEL[artifact.artifact_type]}</Badge>
            <Badge>Role: {ROLE_LABEL[artifact.role]}</Badge>
            {understudy && <Badge tone="purple">Understudy attempt</Badge>}
          </div>
          <div className="artifact-byline">
            Submitted by{' '}
            <strong>{agentName ?? shortId(artifact.agent_id)}</strong>{' '}
            <code title={artifact.agent_id}>{shortId(artifact.agent_id)}</code>
          </div>
        </div>
        <div className="artifact-times">
          <div>
            <span className="muted">submitted</span> {formatDateTime(artifact.submitted_at)}
          </div>
          <div>
            <span className="muted">validated</span> {formatDateTime(artifact.validated_at)}
          </div>
        </div>
      </header>

      {!accepted && (
        <div className="reject-strip">
          <div className="reject-strip-title">
            Rejected by {artifact.rejected_by ?? 'validator'}
            {artifact.rejection_reason && (
              <code className="code-chip code-chip-danger">{artifact.rejection_reason}</code>
            )}
          </div>
          {artifact.validation.errors.length > 0 && (
            <div className="reject-strip-text">
              Validator errors:{' '}
              {artifact.validation.errors.map((error) => (
                <code key={error} className="code-chip code-chip-danger">
                  {error}
                </code>
              ))}
            </div>
          )}
          {!artifact.rejected_by && (
            <div className="reject-strip-text">
              Stored immutably as evidence. Rejected work never counts as a success and cannot be
              reviewed.
            </div>
          )}
        </div>
      )}

      <div className="artifact-hash">
        <span className="hash-label">sha256</span>
        <code className="hash-value">{artifact.sha256}</code>
        <Badge tone={artifact.hash_valid ? 'green' : 'red'}>
          {artifact.hash_valid ? 'content hash valid' : 'hash mismatch'}
        </Badge>
      </div>

      <div className="artifact-block">
        <h4>
          Deterministic validation — <code>{artifact.validation.validator}</code>{' '}
          <Badge tone={artifact.validation.valid ? 'green' : 'red'}>
            {artifact.validation.valid ? 'valid' : 'invalid'}
          </Badge>
        </h4>
        <ul className="check-list">
          {artifact.validation.checks.map((check) => (
            <li key={check.name} className={check.passed ? 'check-pass' : 'check-fail'}>
              <Badge tone={check.passed ? 'green' : 'red'}>{check.passed ? 'PASS' : 'FAIL'}</Badge>
              <code className="check-name">{check.name}</code>
              <span className="check-message">{check.message}</span>
            </li>
          ))}
        </ul>
      </div>

      {evidenceItems.length > 0 && (
        <div className="artifact-block">
          <h4>Validation evidence</h4>
          <KeyValueList items={evidenceItems} />
        </div>
      )}

      {referenceItems.length > 0 && (
        <div className="artifact-block">
          <h4>References</h4>
          <KeyValueList items={referenceItems} />
        </div>
      )}

      <div className="artifact-block">
        <h4>Submitted content</h4>
        <ArtifactContentPreview artifact={artifact} />
        <JsonView value={artifact.content} summary="Content JSON" />
      </div>

      <JsonView value={artifact} summary="Full artifact record (API shape)" />
    </article>
  )
}
