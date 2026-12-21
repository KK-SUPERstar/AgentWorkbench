import type { Json } from '../../api/types'

export type SubscriptionTriggerMode = 'observe' | 'wake'

export interface SubscriptionDraft {
  collaborationId: string
  triggerMode: SubscriptionTriggerMode
  sources: string
  eventKinds: string
}

/** F-04：把表单草稿归一成 POST /sessions/{id}/subscriptions 的 payload。 */
export function buildSubscriptionPayload(draft: SubscriptionDraft): Json {
  const collaborationId = draft.collaborationId.trim()
  if (!collaborationId) throw new Error('collaboration_id is required')
  const sourceIds = draft.sources
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
  const kinds = draft.eventKinds
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
  return {
    collaboration_id: collaborationId,
    trigger_mode: draft.triggerMode,
    ...(sourceIds.length > 0 ? { source_session_ids: sourceIds } : {}),
    ...(kinds.length > 0 ? { event_kinds: kinds } : {}),
  }
}

export function formatSignalAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return '—'
  const value = Math.max(0, Math.round(Number(seconds)))
  if (value < 60) return `${value}s`
  if (value < 3600) return `${Math.floor(value / 60)}m${value % 60}s`
  return `${Math.floor(value / 3600)}h${Math.floor((value % 3600) / 60)}m`
}

export function inboxEntryPreview(item: Json): string {
  const kind = String(item.kind ?? item.event_kind ?? 'event')
  const status = item.status ? ` · ${String(item.status)}` : ''
  return `${kind}${status}`
}