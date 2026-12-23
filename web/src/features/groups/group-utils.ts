import type {
  Group,
  GroupMember,
  GroupMessage,
  GroupProgress,
  IntentAsk,
  IntentSignal,
  MemberIntent,
} from '../../api/types'
import type { Tone } from '../../components/ui/badge'

export type MemberThinking = 'off' | 'high'

export interface NormalizedMemberIntent {
  role: string
  goal: string
  scope: string
  done_criteria: string
  handoff_rule: string
  text: string
  thinking: MemberThinking
}

/** 结构化意图：把 legacy 字符串或结构化对象归一为字段；thinking 缺省按 off。 */
export function normalizeMemberIntent(raw: string | MemberIntent | null | undefined): NormalizedMemberIntent {
  if (!raw) {
    return { role: '', goal: '', scope: '', done_criteria: '', handoff_rule: '', text: '', thinking: 'off' }
  }
  if (typeof raw === 'string') {
    return { role: '', goal: raw, scope: '', done_criteria: '', handoff_rule: '', text: '', thinking: 'off' }
  }
  return {
    role: String(raw.role ?? ''),
    goal: String(raw.goal ?? ''),
    scope: String(raw.scope ?? ''),
    done_criteria: String(raw.done_criteria ?? ''),
    handoff_rule: String(raw.handoff_rule ?? ''),
    text: String(raw.text ?? ''),
    thinking: raw.thinking === 'high' ? 'high' : 'off',
  }
}

/** 结构化意图：提交给后端的值——只有 goal 时回退 legacy 字符串，其余提交对象。 */
export function serializeMemberIntent(intent: NormalizedMemberIntent): string | MemberIntent | null {
  const hasStructured =
    Boolean(intent.role.trim()) ||
    Boolean(intent.scope.trim()) ||
    Boolean(intent.done_criteria.trim()) ||
    Boolean(intent.handoff_rule.trim()) ||
    Boolean(intent.text.trim()) ||
    intent.thinking === 'high'
  if (!intent.goal.trim() && !hasStructured) return null
  if (!hasStructured) return intent.goal.trim()
  return {
    role: intent.role.trim(),
    goal: intent.goal.trim(),
    scope: intent.scope.trim(),
    done_criteria: intent.done_criteria.trim(),
    handoff_rule: intent.handoff_rule.trim(),
    text: intent.text.trim(),
    thinking: intent.thinking,
  }
}

export function validateMemberIntent(intent: NormalizedMemberIntent): 'goal' | 'done_criteria' | null {
  const hasStructured =
    Boolean(intent.role.trim()) ||
    Boolean(intent.scope.trim()) ||
    Boolean(intent.done_criteria.trim()) ||
    Boolean(intent.handoff_rule.trim()) ||
    Boolean(intent.text.trim()) ||
    intent.thinking === 'high'
  // 空意图或只有 goal（回退 legacy 字符串）不强制对象 schema。
  if (!hasStructured) return null
  if (!intent.goal.trim()) return 'goal'
  if (!intent.done_criteria.trim()) return 'done_criteria'
  return null
}

export function memberThinkingEnabled(member: GroupMember): boolean {
  return normalizeMemberIntent(member.member_intent).thinking === 'high'
}

export function intentAskOf(message: GroupMessage): IntentAsk | null {
  const ask = message.metadata?.intent_ask
  if (!ask || typeof ask !== 'object') return null
  return ask as IntentAsk
}

export function openIntentSignals(signals?: IntentSignal[] | null): IntentSignal[] {
  return (signals ?? []).filter((signal) => !signal.status || signal.status === 'open')
}

export function intentSignalTone(kind?: string | null): Tone {
  if (kind === 'blocked') return 'danger'
  if (kind === 'need_info') return 'warning'
  return 'info'
}

export const DEFAULT_GROUP_HANDOFF = 'message' as const

export type GroupMemberActivity = 'speaking' | 'waiting' | 'online' | 'offline'

export interface GroupMemberActivityEntry {
  member: GroupMember
  activity: GroupMemberActivity
}

export function groupStatusTone(status?: string | null): Tone {
  switch (status) {
    case 'active':
      return 'accent'
    case 'paused':
      return 'warning'
    case 'ended':
      return 'success'
    case 'stopped':
      return 'danger'
    case 'archived':
      return 'neutral'
    default:
      return 'neutral'
  }
}

export function verdictTone(verdict?: string | null): 'success' | 'danger' | 'outline' {
  if (verdict === 'accepted' || verdict === 'PASS' || verdict === 'COMPLETE') return 'success'
  if (verdict === 'rejected' || verdict === 'REWORK' || verdict === 'BLOCKED' || verdict === 'INVALID') return 'danger'
  return 'outline'
}

export function reviewSlotLabel(slot?: string | null): string {
  if (slot === 'reviewer_a') return 'A'
  if (slot === 'reviewer_b') return 'B'
  return slot ?? ''
}

export function orderedMembers(group?: Group | null): GroupMember[] {
  return [...(group?.members ?? [])].sort((a, b) => (a.speak_order ?? 0) - (b.speak_order ?? 0))
}

export function speakerMembers(group?: Group | null): GroupMember[] {
  return orderedMembers(group).filter((member) => member.role !== 'user')
}

/** 可由人工消息直接 @ 或派发的执行成员；纯 Chat Reviewer 只消费程序注入证据。 */
export function dispatchableMembers(group?: Group | null): GroupMember[] {
  return speakerMembers(group).filter((member) => member.execution_mode !== 'chat_reviewer')
}

export function groupMemberActivities(
  members: GroupMember[],
  currentSpeakerId?: string | null,
  nextSpeakerId?: string | null,
  groupStatus?: string | null,
): GroupMemberActivityEntry[] {
  const active = groupStatus === 'active'
  const resolvedCurrent = active
    ? currentSpeakerId ?? members.find((member) => member.status === 'running')?.session_id
    : null
  let resolvedNext = active && nextSpeakerId !== resolvedCurrent ? nextSpeakerId : null
  if (active && resolvedCurrent && !resolvedNext) {
    const speakers = members.filter((member) => member.role !== 'user')
    const currentIndex = speakers.findIndex((member) => member.session_id === resolvedCurrent)
    if (currentIndex >= 0 && speakers.length > 1) {
      resolvedNext = speakers[(currentIndex + 1) % speakers.length]?.session_id ?? null
    }
  }

  const entries = members.map((member) => {
    let activity: GroupMemberActivity = 'online'
    if (member.session_id === resolvedCurrent) {
      activity = 'speaking'
    } else if (member.session_id === resolvedNext) {
      activity = 'waiting'
    } else if (
      member.status === 'deleted' ||
      member.status === 'offline' ||
      member.connection_state === 'disconnected' ||
      member.connection_state === 'offline'
    ) {
      activity = 'offline'
    }
    return { member, activity }
  })

  const priority: Record<GroupMemberActivity, number> = {
    speaking: 0,
    waiting: 1,
    online: 2,
    offline: 3,
  }
  return entries.sort((a, b) => priority[a.activity] - priority[b.activity])
}

export function userMember(group?: Group | null): GroupMember | undefined {
  return orderedMembers(group).find((member) => member.role === 'user')
}

export function progressOf(group?: Group | null): GroupProgress {
  return (group?.progress ?? {}) as GroupProgress
}

export function isTerminalStatus(status?: string | null): boolean {
  return status === 'stopped' || status === 'ended' || status === 'archived'
}

export function canSpeak(group?: Group | null): boolean {
  return group?.status === 'active'
}

export function canPause(group?: Group | null): boolean {
  return group?.status === 'active'
}

export function canResume(group?: Group | null): boolean {
  return group?.status === 'paused'
}

export function canStop(group?: Group | null): boolean {
  return group?.status === 'active' || group?.status === 'paused'
}

export function canEdit(group?: Group | null): boolean {
  return Boolean(group) && group?.status !== 'archived'
}

export function canManageMembers(group?: Group | null): boolean {
  return Boolean(group) && group?.status !== 'archived'
}

export function isDivider(message: GroupMessage): boolean {
  return (
    message.kind === 'round' ||
    message.kind === 'verdict' ||
    message.kind === 'retry' ||
    message.kind === 'intent'
  )
}

export function dividerTone(message: GroupMessage): 'default' | 'success' | 'danger' | 'warning' {
  if (message.kind === 'verdict') {
    if (/通过|accepted/i.test(message.content)) return 'success'
    if (/驳回|rejected/i.test(message.content)) return 'danger'
    return 'default'
  }
  if (message.kind === 'intent') {
    if (/blocked/i.test(message.content)) return 'danger'
    return 'warning'
  }
  if (message.kind === 'retry') return 'warning'
  return 'default'
}

export function memberName(
  memberId: string | null | undefined,
  members: GroupMember[],
  fallback?: string | null,
): string {
  if (!memberId) return fallback ?? '—'
  const member = members.find((item) => item.session_id === memberId)
  return member?.name ?? fallback ?? memberId
}

export function messageAuthor(
  message: GroupMessage,
  members: GroupMember[],
  userFallback: string,
): string {
  if (message.role === 'user') {
    return memberName(message.session_id, members, userFallback)
  }
  return memberName(message.session_id, members, message.sender)
}

export function roundLabel(progress: GroupProgress, roundKey: string, maxKey: string): string {
  const round = Number(progress.round_no ?? 0)
  const max = Number(progress.max_rounds ?? 0)
  return max > 0 ? maxKey.replace('{round}', String(round)).replace('{max}', String(max)) : roundKey.replace('{round}', String(round))
}


/** V3 POST /groups returns {group, group_session, members}; older routes return Group. */
export function unwrapCreatedGroup(
  response: Group | { group?: Group } | null | undefined,
): Group {
  const nested = (response as { group?: Group } | null | undefined)?.group
  if (nested) return nested
  return response as Group
}
