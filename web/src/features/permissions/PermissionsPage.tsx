import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk } from '../../api/queries'
import type { PermissionGrant, PermissionRequest } from '../../api/types'
import { useT } from '../../lib/i18n'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { Input } from '../../components/ui/input'
import { PageHeader, Panel, SectionTitle } from '../../components/ui/page'

const QUEUE_STATUS = 'pending,escalated'

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/** Phase 1a minimal console: pending/escalated queue + grants/revoke + legacy hint. */
export function PermissionsPage() {
  const t = useT()
  const queryClient = useQueryClient()
  const [reasons, setReasons] = useState<Record<string, string>>({})
  const [revokeReasons, setRevokeReasons] = useState<Record<string, string>>({})
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const requestsQuery = useQuery({
    queryKey: qk.permissionRequests(QUEUE_STATUS),
    queryFn: () => api.permissionRequests(QUEUE_STATUS),
    refetchInterval: 10_000,
  })
  const grantsQuery = useQuery({
    queryKey: qk.permissionGrants(),
    queryFn: () => api.permissionGrants(),
    refetchInterval: 10_000,
  })

  const requests = useMemo<PermissionRequest[]>(
    () => requestsQuery.data?.items ?? [],
    [requestsQuery.data],
  )
  const pendingRequests = useMemo(
    () => requests.filter((request) => request.status === 'pending'),
    [requests],
  )
  const escalatedRequests = useMemo(
    () => requests.filter((request) => request.status === 'escalated'),
    [requests],
  )
  const grants = useMemo<PermissionGrant[]>(() => grantsQuery.data?.items ?? [], [grantsQuery.data])

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: qk.permissionRequests(QUEUE_STATUS) }),
      queryClient.invalidateQueries({ queryKey: qk.permissionGrants() }),
    ])
  }

  const decide = async (
    request: PermissionRequest,
    action: 'approve' | 'deny' | 'escalate',
  ) => {
    const reason = (reasons[request.id] ?? '').trim()
    if (action === 'escalate' && !reason) {
      setError(t('permissions.escalateNeedsReason'))
      return
    }
    setBusyId(request.id)
    setError(null)
    try {
      if (action === 'approve') await api.approvePermissionRequest(request.id, reason)
      else if (action === 'deny') await api.denyPermissionRequest(request.id, reason)
      else await api.escalatePermissionRequest(request.id, reason)
      setReasons((prev) => ({ ...prev, [request.id]: '' }))
      await refresh()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusyId(null)
    }
  }

  const revoke = async (grant: PermissionGrant) => {
    setBusyId(grant.id)
    setError(null)
    try {
      await api.revokePermissionGrant(grant.id, (revokeReasons[grant.id] ?? '').trim())
      setRevokeReasons((prev) => ({ ...prev, [grant.id]: '' }))
      await refresh()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusyId(null)
    }
  }

  const renderRequest = (request: PermissionRequest) => (
    <div key={request.id} className="space-y-2 rounded-lg border border-border bg-surface-2 p-3">
      <div className="flex flex-wrap items-center gap-2 text-[var(--font-size-sm)]">
        <Badge variant={request.status === 'escalated' ? 'warning' : 'info'}>
          {request.status}
        </Badge>
        <span className="font-semibold text-fg">{request.permission}</span>
        <Badge variant="warning">{request.risk_tier ?? 'high'}</Badge>
        <span className="text-fg-muted">
          {t('permissions.requester')}: {request.requester_session_id}
        </span>
        {request.expires_at ? (
          <span className="text-fg-subtle">
            {t('permissions.expiresAt')}: {request.expires_at}
          </span>
        ) : null}
      </div>
      <div className="text-[var(--font-size-sm)] text-fg">
        {t('permissions.reason')}: {request.reason || '—'}
      </div>
      {request.status === 'escalated' && request.decision_reason ? (
        <div className="text-[var(--font-size-xs)] text-warning">
          {t('permissions.escalatedNote')}: {request.decision_reason}
        </div>
      ) : null}
      {request.scope_json ? (
        <div className="break-all text-[var(--font-size-xs)] text-fg-muted">
          {t('permissions.scopeRecordedOnly')}: {JSON.stringify(request.scope_json)}
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={reasons[request.id] ?? ''}
          onChange={(event) =>
            setReasons((prev) => ({ ...prev, [request.id]: event.target.value }))
          }
          placeholder={t('permissions.decisionReason')}
          className="min-w-[240px] flex-1"
        />
        <Button
          size="sm"
          disabled={busyId !== null}
          onClick={() => void decide(request, 'approve')}
        >
          {t('permissions.approve')}
        </Button>
        <Button
          size="sm"
          variant="danger"
          disabled={busyId !== null}
          onClick={() => void decide(request, 'deny')}
        >
          {t('permissions.deny')}
        </Button>
        {request.status === 'pending' ? (
          <Button
            size="sm"
            variant="secondary"
            disabled={busyId !== null}
            onClick={() => void decide(request, 'escalate')}
          >
            {t('permissions.escalate')}
          </Button>
        ) : null}
      </div>
    </div>
  )

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      <PageHeader title={t('permissions.title')} description={t('permissions.description')} />
      <div className="min-h-0 flex-1 space-y-4 overflow-auto px-[var(--page-pad)] py-4">
        {error ? (
          <div className="rounded-lg border border-danger/40 bg-danger-dim px-3 py-2 text-[var(--font-size-sm)] text-danger">
            {error}
          </div>
        ) : null}

        <div className="grid gap-4 lg:grid-cols-2">
          <Panel className="space-y-3 p-4">
            <SectionTitle hint={t('permissions.queueHint', { count: pendingRequests.length })}>
              {t('permissions.pendingQueue')}
            </SectionTitle>
            {requestsQuery.isLoading ? (
              <div className="text-[var(--font-size-sm)] text-fg-muted">{t('common.loading')}</div>
            ) : pendingRequests.length === 0 ? (
              <div className="text-[var(--font-size-sm)] text-fg-muted">{t('permissions.queueEmpty')}</div>
            ) : (
              pendingRequests.map(renderRequest)
            )}
          </Panel>

          <Panel className="space-y-3 border-warning/40 p-4">
            <SectionTitle hint={t('permissions.escalatedHint', { count: escalatedRequests.length })}>
              {t('permissions.escalatedQueue')}
            </SectionTitle>
            {requestsQuery.isLoading ? (
              <div className="text-[var(--font-size-sm)] text-fg-muted">{t('common.loading')}</div>
            ) : escalatedRequests.length === 0 ? (
              <div className="text-[var(--font-size-sm)] text-fg-muted">{t('permissions.escalatedEmpty')}</div>
            ) : (
              escalatedRequests.map(renderRequest)
            )}
          </Panel>
        </div>

        <Panel className="space-y-3 p-4">
          <SectionTitle hint={t('permissions.grantsHint', { count: grants.length })}>
            {t('permissions.grants')}
          </SectionTitle>
          {grantsQuery.isLoading ? (
            <div className="text-[var(--font-size-sm)] text-fg-muted">{t('common.loading')}</div>
          ) : grants.length === 0 ? (
            <div className="text-[var(--font-size-sm)] text-fg-muted">{t('permissions.grantsEmpty')}</div>
          ) : (
            grants.map((grant) => {
              const revoked = Boolean(grant.revoked_at)
              const legacy = Boolean(grant.legacy_broad_grant)
              return (
                <div key={grant.id} className="space-y-2 rounded-lg border border-border bg-surface-2 p-3">
                  <div className="flex flex-wrap items-center gap-2 text-[var(--font-size-sm)]">
                    <span className="font-semibold text-fg">{grant.permission}</span>
                    <Badge variant="neutral">{grant.risk_tier ?? 'high'}</Badge>
                    {legacy ? (
                      <Badge variant="warning">{t('permissions.legacyBroadGrant')}</Badge>
                    ) : null}
                    {revoked ? <Badge variant="danger">{t('permissions.revoked')}</Badge> : null}
                    <span className="text-fg-muted">
                      {t('permissions.session')}: {grant.session_id}
                    </span>
                    <span className="text-fg-subtle">
                      {t('permissions.grantedBy')}: {grant.granted_by ?? '—'}
                    </span>
                  </div>
                  {legacy ? (
                    <div className="text-[var(--font-size-xs)] text-fg-muted">
                      {t('permissions.legacyHint')}
                    </div>
                  ) : null}
                  {!revoked ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <Input
                        value={revokeReasons[grant.id] ?? ''}
                        onChange={(event) =>
                          setRevokeReasons((prev) => ({ ...prev, [grant.id]: event.target.value }))
                        }
                        placeholder={t('permissions.revokeReason')}
                        className="min-w-[240px] flex-1"
                      />
                      <Button
                        size="sm"
                        variant="danger"
                        disabled={busyId !== null}
                        onClick={() => void revoke(grant)}
                      >
                        {t('permissions.revoke')}
                      </Button>
                    </div>
                  ) : null}
                </div>
              )
            })
          )}
        </Panel>
      </div>
    </div>
  )
}