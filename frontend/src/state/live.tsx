/* eslint-disable react-refresh/only-export-components */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

import {
  ApiError,
  getHealth,
  getSystemStatus,
  listAgents,
  listOwners,
  listTasks,
  verifyAudit,
} from '../api/client'
import type { Agent, AuditVerify, Owner, SystemStatus, Task } from '../api/types'

const TOKEN_STORAGE_KEY = 'agentmesh.operator.token'

function readStoredToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

function writeStoredToken(value: string | null): void {
  try {
    if (value === null) window.sessionStorage.removeItem(TOKEN_STORAGE_KEY)
    else window.sessionStorage.setItem(TOKEN_STORAGE_KEY, value)
  } catch {
    // sessionStorage may be unavailable (private mode / hardened browser).
  }
}

export interface LiveContextValue {
  /** Raw stored token (may be rejected; see authInvalid). */
  token: string | null
  /** Token usable for operator requests (null when absent or rejected). */
  effectiveToken: string | null
  authInvalid: boolean
  signingIn: boolean
  signIn: (rawToken: string) => Promise<{ ok: boolean; error?: string }>
  signOut: () => void

  /** Public, unauthenticated status (polled continuously). */
  status: SystemStatus | null
  statusError: string | null
  backendReachable: boolean | null
  applyStatus: (status: SystemStatus) => void

  /** Operator-gated live data. */
  owners: Owner[] | null
  agents: Agent[] | null
  tasks: Task[] | null
  auditVerify: AuditVerify | null
  loading: boolean
  refreshing: boolean
  liveError: unknown
  lastUpdated: number | null
  /** Increments after each successful operator refresh (used by pages that fetch detail data). */
  tick: number
  refreshAll: () => Promise<void>
  refreshPublic: () => Promise<void>
}

const LiveContext = createContext<LiveContextValue | null>(null)

const PUBLIC_POLL_MS = 4_000
const OPERATOR_POLL_MS = 5_000

export function LiveProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => readStoredToken())
  const [authInvalid, setAuthInvalid] = useState(false)
  const [signingIn, setSigningIn] = useState(false)
  const effectiveToken = authInvalid ? null : token

  const [status, setStatus] = useState<SystemStatus | null>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [backendReachable, setBackendReachable] = useState<boolean | null>(null)

  const [owners, setOwners] = useState<Owner[] | null>(null)
  const [agents, setAgents] = useState<Agent[] | null>(null)
  const [tasks, setTasks] = useState<Task[] | null>(null)
  const [auditVerify, setAuditVerify] = useState<AuditVerify | null>(null)
  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [liveError, setLiveError] = useState<unknown>(null)
  const [lastUpdated, setLastUpdated] = useState<number | null>(null)
  const [tick, setTick] = useState(0)

  const effectiveTokenRef = useRef<string | null>(effectiveToken)
  const publicInFlightRef = useRef(false)
  const operatorSeqRef = useRef(0)
  const operatorInFlightRef = useRef<number | null>(null)

  // -------------------------------------------------------------------------
  // Public status polling
  // -------------------------------------------------------------------------
  const loadPublic = useCallback(async () => {
    if (publicInFlightRef.current) return
    publicInFlightRef.current = true
    try {
      const [statusResult, healthResult] = await Promise.allSettled([
        getSystemStatus(),
        getHealth(),
      ])
      if (statusResult.status === 'fulfilled') {
        setStatus(statusResult.value)
        setStatusError(null)
      } else {
        const reason = statusResult.reason
        setStatusError(reason instanceof Error ? reason.message : 'System status unavailable.')
      }
      setBackendReachable(healthResult.status === 'fulfilled')
    } finally {
      publicInFlightRef.current = false
    }
  }, [])

  // -------------------------------------------------------------------------
  // Operator live data
  // -------------------------------------------------------------------------
  const loadOperator = useCallback(
    async (mode: 'initial' | 'poll' | 'manual') => {
      const activeToken = effectiveTokenRef.current
      if (!activeToken) return
      if (mode !== 'manual' && operatorInFlightRef.current !== null) return

      const seq = ++operatorSeqRef.current
      operatorInFlightRef.current = seq

      try {
        // Yield one microtask before flipping UI flags: this function is also
        // invoked from effects, and React discourages synchronous setState in
        // an effect body.
        await Promise.resolve()
        if (seq !== operatorSeqRef.current) return
        if (mode === 'initial') setLoading(true)
        if (mode === 'manual') setRefreshing(true)

        const results = await Promise.allSettled([
          listOwners(activeToken),
          listAgents(activeToken),
          listTasks(activeToken),
          verifyAudit(activeToken),
        ])
        if (seq !== operatorSeqRef.current) return

        const rejected = results.some(
          (result) =>
            result.status === 'rejected' &&
            result.reason instanceof ApiError &&
            result.reason.status === 401,
        )
        if (rejected) {
          // The bearer token was refused by the backend. Drop cached operator
          // data and require an explicit sign-in with a valid token.
          setAuthInvalid(true)
          setOwners(null)
          setAgents(null)
          setTasks(null)
          setAuditVerify(null)
          setLiveError(null)
          setLastUpdated(null)
          return
        }

        const [ownersResult, agentsResult, tasksResult, verifyResult] = results
        let firstError: unknown = null
        let anySucceeded = false

        if (ownersResult.status === 'fulfilled') {
          setOwners(ownersResult.value)
          anySucceeded = true
        } else firstError = ownersResult.reason
        if (agentsResult.status === 'fulfilled') {
          setAgents(agentsResult.value)
          anySucceeded = true
        } else firstError = firstError ?? agentsResult.reason
        if (tasksResult.status === 'fulfilled') {
          setTasks(tasksResult.value)
          anySucceeded = true
        } else firstError = firstError ?? tasksResult.reason
        if (verifyResult.status === 'fulfilled') {
          setAuditVerify(verifyResult.value)
          anySucceeded = true
        } else firstError = firstError ?? verifyResult.reason

        setLiveError(firstError)
        if (anySucceeded) {
          setLastUpdated(Date.now())
          setTick((value) => value + 1)
        }
      } finally {
        if (operatorInFlightRef.current === seq) operatorInFlightRef.current = null
        if (seq === operatorSeqRef.current) {
          setLoading(false)
          setRefreshing(false)
        }
      }
    },
    [],
  )

  const refreshPublic = useCallback(async () => {
    await loadPublic()
  }, [loadPublic])

  const refreshAll = useCallback(async () => {
    await Promise.all([loadPublic(), loadOperator('manual')])
  }, [loadOperator, loadPublic])

  const applyStatus = useCallback((next: SystemStatus) => {
    setStatus(next)
    setStatusError(null)
    setBackendReachable(true)
  }, [])

  // Poll public status continuously, even without an operator token.
  useEffect(() => {
    void loadPublic()
    const interval = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadPublic()
    }, PUBLIC_POLL_MS)
    const onVisibility = () => {
      if (document.visibilityState !== 'visible') return
      void loadPublic()
      if (effectiveTokenRef.current) void loadOperator('poll')
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.clearInterval(interval)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [loadOperator, loadPublic])

  // Poll operator data only when a token is present and not rejected.
  useEffect(() => {
    effectiveTokenRef.current = effectiveToken
    if (!effectiveToken) {
      operatorSeqRef.current += 1
      operatorInFlightRef.current = null
      return
    }
    void loadOperator('initial')
    const interval = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadOperator('poll')
    }, OPERATOR_POLL_MS)
    return () => window.clearInterval(interval)
  }, [effectiveToken, loadOperator])

  const signIn = useCallback(async (rawToken: string) => {
    const candidate = rawToken.trim()
    if (!candidate) return { ok: false, error: 'Enter the operator admin token.' }

    setSigningIn(true)
    try {
      // Validate the token against an operator-only read endpoint before storing it.
      await listOwners(candidate)
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        return {
          ok: false,
          error: 'The backend rejected this token (invalid admin bearer token).',
        }
      }
      return {
        ok: false,
        error: error instanceof Error ? error.message : 'Could not validate the token.',
      }
    } finally {
      setSigningIn(false)
    }

    writeStoredToken(candidate)
    effectiveTokenRef.current = candidate
    setAuthInvalid(false)
    setToken(candidate)
    return { ok: true }
  }, [])

  const signOut = useCallback(() => {
    writeStoredToken(null)
    effectiveTokenRef.current = null
    operatorSeqRef.current += 1
    operatorInFlightRef.current = null
    setToken(null)
    setAuthInvalid(false)
    setOwners(null)
    setAgents(null)
    setTasks(null)
    setAuditVerify(null)
    setLiveError(null)
    setLastUpdated(null)
    setLoading(false)
    setRefreshing(false)
  }, [])

  const value = useMemo<LiveContextValue>(
    () => ({
      token,
      effectiveToken,
      authInvalid,
      signingIn,
      signIn,
      signOut,
      status,
      statusError,
      backendReachable,
      applyStatus,
      owners,
      agents,
      tasks,
      auditVerify,
      loading,
      refreshing,
      liveError,
      lastUpdated,
      tick,
      refreshAll,
      refreshPublic,
    }),
    [
      token,
      effectiveToken,
      authInvalid,
      signingIn,
      signIn,
      signOut,
      status,
      statusError,
      backendReachable,
      applyStatus,
      owners,
      agents,
      tasks,
      auditVerify,
      loading,
      refreshing,
      liveError,
      lastUpdated,
      tick,
      refreshAll,
      refreshPublic,
    ],
  )

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>
}

export function useLive(): LiveContextValue {
  const context = useContext(LiveContext)
  if (context === null) throw new Error('useLive must be used inside <LiveProvider>')
  return context
}
