import {
  Archive,
  ArrowLeft,
  MoreHorizontal,
  Pause,
  Pencil,
  Play,
  Square,
  Trash2,
  Users,
  Waypoints,
  X,
} from 'lucide-react'
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk, useGroup, useGroupMessages, useGroupProgress, useGroups } from '../../api/queries'
import type { Group } from '../../api/types'
import { useT } from '../../lib/i18n'
import { cn } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
import { useEventsStore } from '../../stores/events'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { EmptyState } from '../../components/ui/empty-state'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '../../components/ui/menu'
import { LoadingBlock } from '../../components/ui/spinner'
import { ConfirmDialog } from './ConfirmDialog'
import { EditGroupDialog } from './EditGroupDialog'
import { GroupComposer } from './GroupComposer'
import { GroupMemberStatusRail } from './GroupMemberStatusRail'
import { GroupRoutingDialog } from './GroupRoutingDialog'
import { GroupTaskBoard } from './GroupTaskBoard'
import { GroupTimeline } from './GroupTimeline'
import { MemberManagerDialog } from './MemberManagerDialog'
import {
  canEdit,
  canManageMembers,
  canPause,
  canResume,
  canStop,
  groupStatusTone,
  isTerminalStatus,
  memberName,
  openIntentSignals,
  orderedMembers,
  progressOf,
  reviewSlotLabel,
  verdictTone,
} from './group-utils'

type ConfirmKind = 'stop' | 'archive' | 'delete'

export function GroupDetail({
  groupId,
  onBack,
  onDeleted,
}: {
  groupId: string
  onBack: () => void
  onDeleted: () => void
}) {
  const t = useT()
  const queryClient = useQueryClient()
  const groupsQuery = useGroups()
  const detailQuery = useGroup(groupId)
  const progressQuery = useGroupProgress(groupId)
  const messagesQuery = useGroupMessages(groupId)
  const liveMap = useAppStore((state) => state.live)
  const pushToast = useAppStore((state) => state.pushToast)
  const noticesMap = useEventsStore((state) => state.notices)
  const dismissNotice = useEventsStore((state) => state.dismissNotice)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<ConfirmKind | null>(null)
  const [editOpen, setEditOpen] = useState(false)
  const [membersOpen, setMembersOpen] = useState(false)
  const [routingOpen, setRoutingOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const fallback = groupsQuery.data?.find((item) => item.id === groupId)
  const group: Group | undefined = detailQuery.data ?? fallback
  const progress = progressQuery.data ?? progressOf(group)
  const members = orderedMembers(group)
  const sessionNameMap = new Map(
    members.map((member) => [member.session_id, member.name ?? member.session_id]),
  )
  const memberSessionIds = members.map((member) => member.session_id)
  const notices = noticesMap[groupId] ?? []

  let activeLive: { memberId: string; name: string; text: string; tools: number } | null = null
  for (const member of members) {
    const entry = liveMap[member.session_id]
    if (entry?.running) {
      activeLive = {
        memberId: member.session_id,
        name: member.name ?? member.session_id,
        text: entry.text,
        tools: entry.tools.length,
      }
      break
    }
  }

  const collabRunning = progress.collaboration_status === 'running'
  const currentSpeakerName = activeLive
    ? activeLive.name
    : progress.current_speaker
      ? (members.find((member) => member.session_id === progress.current_speaker)?.name ??
        progress.current_speaker)
      : null
  const currentSpeakerId = activeLive?.memberId ?? progress.current_speaker ?? null

  const invalidate = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: qk.groups }),
      queryClient.invalidateQueries({ queryKey: qk.group(groupId) }),
      queryClient.invalidateQueries({ queryKey: qk.groupProgress(groupId) }),
      queryClient.invalidateQueries({ queryKey: qk.messages(`group:${groupId}`) }),
    ])
  }

  const runControl = async (action: 'pause' | 'resume' | 'stop' | 'archive' | 'delete') => {
    setBusyAction(action)
    setError(null)
    try {
      if (action === 'pause') {
        await api.pauseGroup(groupId)
        pushToast({ kind: 'info', title: t('group.toast.paused') })
      } else if (action === 'resume') {
        await api.resumeGroup(groupId)
        pushToast({ kind: 'success', title: t('group.toast.resumed') })
      } else if (action === 'stop') {
        await api.stopGroup(groupId)
        pushToast({ kind: 'info', title: t('group.toast.stopped') })
      } else if (action === 'archive') {
        await api.archiveGroup(groupId)
        pushToast({ kind: 'info', title: t('group.toast.archived') })
      } else {
        await api.deleteGroup(groupId)
        pushToast({ kind: 'info', title: t('group.toast.deleted') })
        setConfirm(null)
        onDeleted()
        return
      }
      setConfirm(null)
      await invalidate()
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err)
      setError(message)
      pushToast({ kind: 'error', title: t('group.error.control'), detail: message })
    } finally {
      setBusyAction(null)
    }
  }

  const reasonLabel = (reason?: string | null): string => {
    if (!reason) return '—'
    const key = `group.reason.${reason}`
    const label = t(key)
    return label === key ? reason : label
  }

  // 结构化意图：成员 open 的意图信号（blocked / need_info 会暂停接力，handoff 仅声明交接）。
  const signals = openIntentSignals(group?.intent_signals)
  const signalLabel = (kind: string): string => {
    const key = `group.intent.signal.${kind}`
    const label = t(key)
    return label === key ? kind : label
  }

  if (!group) {
    if (detailQuery.isLoading || groupsQuery.isLoading) {
      return <LoadingBlock label={t('common.loading')} className="h-full" />
    }
    return (
      <div className="flex h-full flex-col">
        <div className="flex items-center gap-2 border-b border-border px-4 py-3">
          <Button size="icon-sm" variant="ghost" aria-label={t('common.back')} onClick={onBack}>
            <ArrowLeft />
          </Button>
          <span className="text-[var(--font-size-sm)] text-fg-muted">{t('group.detail.loadFailed')}</span>
        </div>
        <div className="flex flex-1 items-center justify-center px-6">
          <EmptyState title={t('group.detail.loadFailed')} hint={t('group.select.hint')} />
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="shrink-0 border-b border-border">
        <div className="flex items-start gap-3 px-4 py-3">
          <Button
            size="icon-sm"
            variant="ghost"
            className="lg:hidden"
            aria-label={t('common.back')}
            onClick={onBack}
          >
            <ArrowLeft />
          </Button>
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h2 className="truncate text-[var(--font-size-lg)] font-semibold text-fg">{group.name}</h2>
              <Badge variant={groupStatusTone(group.status)}>
                {t(`group.status.${group.status}`) === `group.status.${group.status}`
                  ? group.status
                  : t(`group.status.${group.status}`)}
              </Badge>
              {progress.verdict ? (
                <Badge variant={verdictTone(progress.verdict)}>
                  {progress.verdict === 'accepted'
                    ? t('group.verdict.accepted')
                    : t('group.verdict.rejected')}
                </Badge>
              ) : null}
              <Badge variant="outline">
                {group.auto_relay ? t('group.autoRelay') : t('group.manualRelay')}
              </Badge>
              {Number(group.routes?.length ?? 0) > 0 ? (
                <Badge variant="info">
                  {t('group.routing.count', { count: group.routes?.length ?? 0 })}
                </Badge>
              ) : null}
            </div>
            <p className="mt-1 line-clamp-2 text-[var(--font-size-sm)] leading-relaxed text-fg-muted">
              {group.objective?.trim() || t('group.objectiveEmpty')}
            </p>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-fg-subtle">
              <span>
                {Number(progress.max_rounds ?? 0) > 0
                  ? t('group.roundMax', {
                      round: progress.round_no ?? 0,
                      max: progress.max_rounds ?? 0,
                    })
                  : t('group.round', { round: progress.round_no ?? 0 })}
              </span>
              <span>{t('group.memberCount', { count: members.length })}</span>
              <span>{t('group.progress.deliveries', { count: progress.delivery_count ?? 0 })}</span>
              <span>{t('group.progress.turns', { count: progress.turn_count ?? 0 })}</span>
              {Number(progress.pending_interjections ?? 0) > 0 ? (
                <span className="text-warning">
                  {t('group.progress.pending', { count: progress.pending_interjections ?? 0 })}
                </span>
              ) : null}
              {currentSpeakerName ? (
                <span className="truncate">
                  {t('group.currentSpeaker')}: {currentSpeakerName}
                </span>
              ) : null}
              {isTerminalStatus(group.status) && group.ended_reason ? (
                <span className="truncate">
                  {t('group.endedReason')}: {reasonLabel(group.ended_reason)}
                </span>
              ) : null}
            </div>
            {progress.verdict === 'rejected' && progress.verdict_reason ? (
              <p className="mt-1 text-[11px] text-danger">{progress.verdict_reason}</p>
            ) : null}
            {signals.map((signal) => (
              <div
                key={signal.id}
                data-intent-signal={signal.kind}
                className={cn(
                  'mt-1.5 rounded-md border px-2.5 py-1.5 text-[11px] leading-relaxed',
                  signal.kind === 'blocked'
                    ? 'border-danger/40 bg-danger-dim text-danger'
                    : signal.kind === 'need_info'
                      ? 'border-warning/40 bg-warning-dim text-warning'
                      : 'border-[var(--accent-border)] bg-surface-2 text-fg-muted',
                )}
              >
                <span className="font-medium">
                  {memberName(signal.session_id, members, signal.session_id)}
                </span>
                {' · '}
                {signalLabel(signal.kind)}
                {signal.reason ? `：${signal.reason}` : ''}
                {signal.kind !== 'handoff' ? (
                  <span className="block text-[10px] text-fg-muted">
                    {t('group.intent.signal.pausedHint')}
                  </span>
                ) : null}
              </div>
            ))}
            {group.done_criteria_reports && group.done_criteria_reports.length > 0 ? (
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[10px] text-fg-subtle">
                <span>{t('group.doneCriteria.title')}</span>
                {group.done_criteria_reports.map((report) => {
                  const row = report as Record<string, unknown>
                  const ok = Boolean(row.satisfied)
                  const sid = String(row.session_id ?? '')
                  return (
                    <Badge
                      key={String(row.id ?? sid)}
                      variant={ok ? 'success' : 'danger'}
                      title={String(row.evidence ?? '')}
                    >
                      {memberName(sid, members, sid)} ·{' '}
                      {ok ? t('group.doneCriteria.ok') : t('group.doneCriteria.no')}
                    </Badge>
                  )
                })}
              </div>
            ) : null}
          </div>

          <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
            {canResume(group) ? (
              <Button size="sm" variant="secondary" disabled={busyAction !== null} onClick={() => void runControl('resume')}>
                <Play /> {t('group.action.resume')}
              </Button>
            ) : null}
            {canPause(group) ? (
              <Button size="sm" variant="secondary" disabled={busyAction !== null} onClick={() => void runControl('pause')}>
                <Pause /> {t('group.action.pause')}
              </Button>
            ) : null}
            {canStop(group) ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="group-stop"
                disabled={busyAction !== null}
                onClick={() => setConfirm('stop')}
              >
                <Square className="fill-current" /> {t('group.action.stop')}
              </Button>
            ) : null}
            {canEdit(group) ? (
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={t('group.action.edit')}
                title={t('group.action.edit')}
                onClick={() => setEditOpen(true)}
              >
                <Pencil />
              </Button>
            ) : null}
            {canManageMembers(group) ? (
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={t('group.routing.action')}
                title={t('group.routing.action')}
                onClick={() => setRoutingOpen(true)}
              >
                <Waypoints />
              </Button>
            ) : null}
            {canManageMembers(group) ? (
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={t('group.action.members')}
                title={t('group.action.members')}
                onClick={() => setMembersOpen(true)}
              >
                <Users />
              </Button>
            ) : null}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="icon-sm" variant="ghost" aria-label={t('common.more')}>
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-44">
                {group.status !== 'archived' ? (
                  <DropdownMenuItem
                    disabled={Boolean(busyAction)}
                    onSelect={() => setConfirm('archive')}
                  >
                    <Archive /> {t('group.action.archive')}
                  </DropdownMenuItem>
                ) : null}
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  className="text-danger"
                  disabled={Boolean(busyAction)}
                  onSelect={() => setConfirm('delete')}
                >
                  <Trash2 /> {t('group.action.delete')}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        <GroupMemberStatusRail
          members={members}
          currentSpeakerId={currentSpeakerId}
          nextSpeakerId={progress.next_speaker}
          groupStatus={group.status}
        />

        {notices.length > 0 ? (
          <div className="flex flex-col gap-1 px-4 pb-2">
            {notices.map((notice) => (
              <div
                key={notice.id}
                className="flex items-center gap-2 rounded-md border border-info/30 bg-info-dim px-2.5 py-1 text-[11px] text-fg-muted"
              >
                <span className="min-w-0 flex-1">{notice.text}</span>
                <button
                  type="button"
                  aria-label={t('group.notice.dismiss')}
                  onClick={() => dismissNotice(groupId, notice.id)}
                  className="flex size-4 shrink-0 items-center justify-center rounded text-fg-subtle hover:bg-surface-3 hover:text-fg focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--border-focus)]"
                >
                  <X size={10} />
                </button>
              </div>
            ))}
          </div>
        ) : null}

        {error ? (
          <div className="mx-4 mb-2 rounded-md border border-danger/40 bg-danger-dim px-3 py-1.5 text-[11px] text-danger">
            {error}
          </div>
        ) : null}
      </header>

      <div className="flex min-h-0 flex-1 flex-col">
        {group.task_id ? (
          <GroupTaskBoard
            taskId={group.task_id}
            memberSessionIds={memberSessionIds}
            sessionNameById={sessionNameMap}
          />
        ) : null}
        {(group.review_rounds ?? []).length > 0 ? (
          <div className="flex shrink-0 flex-col gap-1.5 border-b border-border px-4 py-2">
            {group.review_rounds!.map((round) => (
              <div key={round.id} className="rounded-md border border-border bg-surface-1 px-2.5 py-1.5">
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="font-medium">{t('group.review.round', { round: round.round_no })}</span>
                  <Badge variant={verdictTone(round.decision)}>{round.decision}</Badge>
                  <span className="text-fg-subtle">{round.status}</span>
                  {round.error ? <span className="text-danger">{round.error}</span> : null}
                </div>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {round.reports.map((report) => (
                    <Badge key={report.id} variant={verdictTone(report.verdict)} title={report.summary || report.error || ''}>
                      {reviewSlotLabel(report.reviewer_slot)} · {report.verdict}
                      {report.findings.length > 0 ? ` · ${report.findings.length}` : ''}
                    </Badge>
                  ))}
                </div>
                {round.reports.flatMap((report) => report.findings).map((finding, index) => (
                  <div key={`${round.id}-${index}`} className="mt-1 text-[10px] text-fg-muted">
                    {finding.severity ? `[${finding.severity}] ` : ''}
                    {finding.file ? `${finding.file}${finding.line ? `:${finding.line}` : ''} — ` : ''}
                    {finding.reason ?? ''}
                    {finding.required_fix ? ` → ${finding.required_fix}` : ''}
                  </div>
                ))}
              </div>
            ))}
          </div>
        ) : null}
        <div className="min-h-0 flex-1">
          <GroupTimeline
            messages={messagesQuery.data ?? []}
            members={members}
            live={activeLive}
            isLoading={messagesQuery.isLoading}
          />
        </div>
      </div>

      <GroupComposer group={group} running={Boolean(activeLive)} />

      {editOpen ? (
        <EditGroupDialog
          group={group}
          running={collabRunning}
          onOpenChange={(open) => {
            if (!open) setEditOpen(false)
          }}
        />
      ) : null}

      {membersOpen ? (
        <MemberManagerDialog
          group={group}
          onOpenChange={(open) => {
            if (!open) setMembersOpen(false)
          }}
        />
      ) : null}

      {routingOpen ? (
        <GroupRoutingDialog
          group={group}
          open={routingOpen}
          onOpenChange={(open) => setRoutingOpen(open)}
        />
      ) : null}

      <ConfirmDialog
        open={confirm !== null}
        title={
          confirm === 'stop'
            ? `${t('group.action.stop')} · ${group.name}`
            : confirm === 'archive'
              ? `${t('group.action.archive')} · ${group.name}`
              : `${t('group.action.delete')} · ${group.name}`
        }
        description={
          confirm === 'stop'
            ? t('group.confirm.stop')
            : confirm === 'archive'
              ? t('group.confirm.archive')
              : t('group.confirm.delete')
        }
        confirmLabel={
          confirm === 'stop'
            ? t('group.action.stop')
            : confirm === 'archive'
              ? t('group.action.archive')
              : t('common.delete')
        }
        busy={Boolean(busyAction)}
        onOpenChange={(open) => {
          if (!open) setConfirm(null)
        }}
        onConfirm={() => {
          if (!confirm) return
          void runControl(confirm)
        }}
      />
    </div>
  )
}
