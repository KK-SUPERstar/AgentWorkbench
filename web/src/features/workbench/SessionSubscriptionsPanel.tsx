import { useState } from 'react'
import { Bell, Inbox, Plus, Trash2 } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk, useSubscriptionInbox, useSubscriptionStatus, useSubscriptions } from '../../api/queries'
import type { Json, Subscription } from '../../api/types'
import { useT } from '../../lib/i18n'
import { shortId } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { EmptyState } from '../../components/ui/empty-state'
import { Input } from '../../components/ui/input'
import { SectionTitle } from '../../components/ui/page'
import { Skeleton } from '../../components/ui/spinner'
import {
  buildSubscriptionPayload,
  inboxEntryPreview,
  type SubscriptionTriggerMode,
} from './subscription-utils'

/** F-04：会话订阅与收件箱管理（创建、启停、删除、查看 inbox）。 */
export function SessionSubscriptionsPanel({ sessionId }: { sessionId: string }) {
  const t = useT()
  const queryClient = useQueryClient()
  const pushToast = useAppStore((state) => state.pushToast)
  const subscriptions = useSubscriptions(sessionId)
  const inbox = useSubscriptionInbox(sessionId, 30)
  const status = useSubscriptionStatus(sessionId)
  const [collaborationId, setCollaborationId] = useState('')
  const [triggerMode, setTriggerMode] = useState<SubscriptionTriggerMode>('observe')
  const [sources, setSources] = useState('')
  const [eventKinds, setEventKinds] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: qk.subscriptions(sessionId) }),
      queryClient.invalidateQueries({ queryKey: qk.inbox(sessionId) }),
      queryClient.invalidateQueries({ queryKey: qk.subscriptionStatus(sessionId) }),
      queryClient.invalidateQueries({ queryKey: qk.context(sessionId) }),
    ])
  }

  const create = async () => {
    setError(null)
    let payload: Json
    try {
      payload = buildSubscriptionPayload({ collaborationId, triggerMode, sources, eventKinds })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      return
    }
    setBusy(true)
    try {
      await api.createSubscription(sessionId, payload)
      await refresh()
      setCollaborationId('')
      setSources('')
      setEventKinds('')
      pushToast({ kind: 'success', title: t('inspector.subs.created') })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const toggle = async (sub: Subscription) => {
    setBusy(true)
    setError(null)
    try {
      await api.setSubscriptionEnabled(sub.id, sub.enabled === false)
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const remove = async (sub: Subscription) => {
    setBusy(true)
    setError(null)
    try {
      await api.deleteSubscription(sub.id)
      await refresh()
      pushToast({ kind: 'success', title: t('inspector.subs.deleted') })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const items = subscriptions.data ?? []
  const inboxItems = inbox.data ?? []

  return (
    <section className="flex flex-col gap-2">
      <SectionTitle hint={`${items.length}`}>{t('inspector.subs.title')}</SectionTitle>
      {status.data ? (
        <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-fg-subtle">
          <Badge variant={status.data.state === 'blocked' ? 'danger' : status.data.state === 'watching' ? 'success' : 'neutral'}>
            {t(`inspector.subs.state.${String(status.data.state ?? 'not_subscribed')}`)}
          </Badge>
          <span>
            {t('inspector.subs.statusCounts', {
              watching: String(status.data.watching ?? 0),
              paused: String(status.data.paused ?? 0),
              blocked: String(status.data.blocked ?? 0),
            })}
          </span>
        </div>
      ) : null}
      {subscriptions.isLoading ? (
        <Skeleton className="h-16" />
      ) : items.length === 0 ? (
        <EmptyState compact icon={<Bell />} title={t('inspector.subs.empty')} />
      ) : (
        <div className="flex flex-col gap-1.5">
          {items.map((sub) => {
            const enabled = sub.enabled !== false
            return (
              <div key={sub.id} className="rounded-lg border border-border bg-surface-2 px-2.5 py-2 text-[11px]">
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-mono text-fg" title={String(sub.collaboration_id ?? '')}>
                    {t('inspector.subs.collab')} {shortId(String(sub.collaboration_id ?? sub.id), 12)}
                  </span>
                  <div className="flex items-center gap-1">
                    <Badge variant={enabled ? 'success' : 'neutral'}>
                      {enabled ? t('inspector.subs.enabled') : t('inspector.subs.disabled')}
                    </Badge>
                    <Badge variant="outline">{sub.trigger_mode ?? 'observe'}</Badge>
                  </div>
                </div>
                <div className="mt-1 flex items-center justify-between gap-2 text-fg-subtle">
                  <span className="truncate">
                    {sub.expires_at ? `expires ${String(sub.expires_at)}` : shortId(sub.id, 10)}
                  </span>
                  <div className="flex items-center gap-1">
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => void toggle(sub)}>
                      {enabled ? t('inspector.subs.disabled') : t('inspector.subs.enabled')}
                    </Button>
                    <Button
                      size="icon-xs"
                      variant="ghost"
                      disabled={busy}
                      aria-label={t('inspector.subs.delete')}
                      onClick={() => void remove(sub)}
                    >
                      <Trash2 />
                    </Button>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}

      <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-2 p-2.5">
        <Input
          value={collaborationId}
          onChange={(event) => setCollaborationId(event.target.value)}
          placeholder={t('inspector.subs.collab') + ' id'}
          aria-label={t('inspector.subs.collab')}
          spellCheck={false}
        />
        <div className="flex gap-1.5">
          <select
            value={triggerMode}
            onChange={(event) =>
              setTriggerMode(event.target.value === 'wake' ? 'wake' : 'observe')
            }
            className="h-8 flex-1 rounded-lg border border-border bg-surface-2 px-2 text-[11px] text-fg focus:border-[var(--border-focus)] focus:outline-none"
            aria-label={t('inspector.subs.mode')}
          >
            <option value="observe">{t('inspector.subs.observe')}</option>
            <option value="wake">{t('inspector.subs.wake')}</option>
          </select>
          <Input
            value={sources}
            onChange={(event) => setSources(event.target.value)}
            placeholder={t('inspector.subs.sources')}
            aria-label={t('inspector.subs.sources')}
            spellCheck={false}
          />
        </div>
        <div className="flex gap-1.5">
          <Input
            value={eventKinds}
            onChange={(event) => setEventKinds(event.target.value)}
            placeholder={t('inspector.subs.kinds')}
            aria-label={t('inspector.subs.kinds')}
            spellCheck={false}
          />
          <Button size="sm" disabled={busy || !collaborationId.trim()} onClick={() => void create()}>
            <Plus size={12} />
            {t('inspector.subs.create')}
          </Button>
        </div>
        {error ? <span className="text-[10px] text-danger">{error}</span> : null}
      </div>

      <div className="rounded-lg border border-border bg-surface-2 p-2.5">
        <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-fg-muted">
          <Inbox size={12} />
          {t('inspector.subs.inbox')}
          <span className="text-fg-subtle">({inboxItems.length})</span>
        </div>
        {inboxItems.length === 0 ? (
          <div className="text-[10px] text-fg-subtle">{t('inspector.subs.inboxEmpty')}</div>
        ) : (
          <div className="flex max-h-40 flex-col gap-1 overflow-y-auto">
            {inboxItems.slice(0, 10).map((item, index) => (
              <div key={String(item.id ?? index)} className="flex items-center justify-between gap-2 text-[10px]">
                <span className="truncate font-mono text-fg-muted">{inboxEntryPreview(item)}</span>
                <span className="shrink-0 text-fg-subtle">
                  {String(item.created_at ?? item.received_at ?? '').slice(11, 19)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  )
}