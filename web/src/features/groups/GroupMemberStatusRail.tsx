import { ArrowRight, Bot } from 'lucide-react'
import type { GroupMember } from '../../api/types'
import { useT } from '../../lib/i18n'
import { cn } from '../../lib/utils'
import { Badge } from '../../components/ui/badge'
import {
  groupMemberActivities,
  memberThinkingEnabled,
  type GroupMemberActivity,
} from './group-utils'

const activityTone: Record<GroupMemberActivity, string> = {
  speaking: 'border-success/45 bg-success-dim text-success',
  waiting: 'border-warning/45 bg-warning-dim text-warning',
  online: 'border-border bg-surface-2 text-fg-muted',
  offline: 'border-border bg-surface-1 text-fg-subtle opacity-65',
}

const dotTone: Record<GroupMemberActivity, string> = {
  speaking: 'bg-success pulse-live',
  waiting: 'bg-warning animate-pulse',
  online: 'bg-success',
  offline: 'bg-fg-subtle',
}

export function GroupMemberStatusRail({
  members,
  currentSpeakerId,
  nextSpeakerId,
  groupStatus,
}: {
  members: GroupMember[]
  currentSpeakerId?: string | null
  nextSpeakerId?: string | null
  groupStatus?: string | null
}) {
  const t = useT()
  const entries = groupMemberActivities(members, currentSpeakerId, nextSpeakerId, groupStatus)
  if (entries.length === 0) return null

  return (
    <section className="border-t border-border/70 px-4 py-2.5" aria-label={t('group.memberStatus.title')}>
      <div className="flex items-center gap-2 overflow-x-auto pb-0.5">
        {entries.map(({ member, activity }, index) => {
          const showRelayArrow = index === 1 && entries[0]?.activity === 'speaking' && activity === 'waiting'
          return (
            <div key={member.session_id} className="flex shrink-0 items-center gap-2">
              {showRelayArrow ? (
                <div
                  className="flex items-center gap-1 text-[10px] font-medium text-accent"
                  title={t('group.memberStatus.handoff')}
                  aria-label={t('group.memberStatus.handoff')}
                  data-testid="group-member-handoff-arrow"
                >
                  <span className="hidden sm:inline">{t('group.memberStatus.handoff')}</span>
                  <ArrowRight size={16} className="animate-pulse" />
                </div>
              ) : null}
              <div
                className={cn(
                  'flex min-w-[148px] items-center gap-2 rounded-lg border px-2.5 py-2 transition-colors',
                  activityTone[activity],
                )}
                data-testid={`group-member-status-${activity}`}
              >
                <div className="relative flex size-7 shrink-0 items-center justify-center rounded-full bg-surface-3 text-fg-muted">
                  <Bot size={14} />
                  <span
                    className={cn(
                      'absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full border-2 border-surface-2',
                      dotTone[activity],
                    )}
                  />
                </div>
                <div className="min-w-0">
                  <div className="max-w-[170px] truncate text-[11px] font-semibold text-fg">
                    {member.name ?? member.session_id}
                  </div>
                  <div className="mt-0.5 flex items-center gap-1 text-[10px] font-medium">
                    <span>{t(`group.memberStatus.${activity}`)}</span>
                    {member.model_display_name ? (
                      <span className="max-w-[100px] truncate font-normal text-fg-subtle">
                        · {member.model_display_name}
                      </span>
                    ) : null}
                    {member.execution_mode === 'chat_reviewer' ? (
                      <Badge variant="outline" className="px-1 py-0 text-[9px]">
                        {member.reviewer_slot === 'reviewer_a' ? 'A' : member.reviewer_slot === 'reviewer_b' ? 'B' : 'Reviewer'}
                      </Badge>
                    ) : null}
                    {memberThinkingEnabled(member) ? (
                      <Badge
                        variant={member.model_supports_thinking === false ? 'warning' : 'accent'}
                        className="px-1 py-0 text-[9px]"
                        title={
                          member.model_supports_thinking === false
                            ? t('group.dialog.member.thinking.unsupported')
                            : undefined
                        }
                        data-testid={`member-thinking-badge-${member.session_id}`}
                      >
                        {t('group.member.thinkingBadge')}
                      </Badge>
                    ) : null}
                  </div>
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </section>
  )
}
