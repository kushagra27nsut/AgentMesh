import { useEffect } from 'react'

import { Layout } from './components/Layout'
import { Card, PageHeader } from './components/ui'
import { useHashRoute } from './hooks/useHashRoute'
import { AgentsPage } from './pages/AgentsPage'
import { AttackEvidencePage } from './pages/AttackEvidencePage'
import { AuditPage } from './pages/AuditPage'
import { DemoEvidencePage } from './pages/DemoEvidencePage'
import { OverviewPage } from './pages/OverviewPage'
import { OversightPage } from './pages/OversightPage'
import { TasksPage } from './pages/TasksPage'
import { TrustPage } from './pages/TrustPage'
import { LiveProvider } from './state/live'

const TITLES: Record<string, string> = {
  overview: 'Network Overview',
  agents: 'Agent Directory',
  tasks: 'Task Explorer',
  trust: 'Trust & Reputation',
  audit: 'Audit Log',
  oversight: 'Human Oversight',
  evidence: 'Static Evidence',
}

function NotFound({ path }: { path: string }) {
  return (
    <>
      <PageHeader
        eyebrow="Unknown route"
        title="Page not found"
        description={`No console page is mapped to ${path}.`}
      />
      <Card title="Try one of these pages">
        <ul className="plain-list">
          <li>
            <a href="#/overview">Network Overview</a> — live e-stop status, agents, tasks and trust
          </li>
          <li>
            <a href="#/agents">Agent Directory</a> — owner, capabilities, presence, eligibility
          </li>
          <li>
            <a href="#/tasks">Task Explorer</a> — assignments, artifacts, Understudy rematching
          </li>
          <li>
            <a href="#/trust">Trust &amp; Reputation</a> — outcomes versus bounded reviews
          </li>
          <li>
            <a href="#/audit">Audit Log</a> — chronological hash-chained events
          </li>
          <li>
            <a href="#/oversight">Human Oversight</a> — e-stop, suspension, permissions, cancel
          </li>
          <li>
            <a href="#/evidence/demo">Demo Run evidence</a> — static, no token required
          </li>
          <li>
            <a href="#/evidence/attacks">Attack Reports</a> — static, no token required
          </li>
        </ul>
      </Card>
    </>
  )
}

function RouteView({ segments }: { segments: string[] }) {
  const page = segments[0] ?? 'overview'

  switch (page) {
    case 'overview':
      return segments.length <= 1 ? <OverviewPage /> : <NotFound path={`/${segments.join('/')}`} />
    case 'agents':
      return segments.length <= 1 ? <AgentsPage /> : <NotFound path={`/${segments.join('/')}`} />
    case 'tasks':
      if (segments.length === 1) return <TasksPage />
      if (segments.length === 2) return <TasksPage initialTaskId={segments[1]} />
      return <NotFound path={`/${segments.join('/')}`} />
    case 'trust':
      return segments.length <= 1 ? <TrustPage /> : <NotFound path={`/${segments.join('/')}`} />
    case 'audit':
      return segments.length <= 1 ? <AuditPage /> : <NotFound path={`/${segments.join('/')}`} />
    case 'oversight':
      return segments.length <= 1 ? <OversightPage /> : <NotFound path={`/${segments.join('/')}`} />
    case 'evidence': {
      const which = segments[1] ?? 'demo'
      if (segments.length <= 2 && which === 'demo') return <DemoEvidencePage />
      if (segments.length <= 2 && which === 'attacks') return <AttackEvidencePage />
      return <NotFound path={`/${segments.join('/')}`} />
    }
    default:
      return <NotFound path={`/${segments.join('/')}`} />
  }
}

export default function App() {
  const route = useHashRoute()
  const page = route.segments[0] ?? 'overview'

  useEffect(() => {
    const evidenceTarget = route.segments[1] ?? 'demo'
    const evidenceValid =
      route.segments.length <= 2 && (evidenceTarget === 'demo' || evidenceTarget === 'attacks')
    const suffix =
      page === 'evidence'
        ? evidenceValid
          ? evidenceTarget === 'attacks'
            ? 'Attack Reports'
            : 'Demo Run'
          : null
        : TITLES[page] ?? null
    document.title = suffix
      ? `${suffix} · AgentMesh Operator Console`
      : 'Page not found · AgentMesh Operator Console'
  }, [page, route.segments])

  return (
    <LiveProvider>
      <Layout route={route}>
        <RouteView segments={route.segments} />
      </Layout>
    </LiveProvider>
  )
}
