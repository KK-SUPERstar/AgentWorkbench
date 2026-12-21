import { ArrowLeft, CheckCircle2, FolderOpen, History, UsersRound } from 'lucide-react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  useAgents,
  useGroups,
  useSessions,
  useTask,
  useTaskDeliveries,
  useTaskSessions,
  useTaskTurns,
} from '../../api/queries'
import type { Session } from '../../api/types'
import { useT } from '../../lib/i18n'
import { formatTime } from '../../lib/utils'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { LoadingBlock } from '../../components/ui/spinner'
import { PageHeader, Panel, SectionTitle } from '../../components/ui/page'
import { taskPercent, taskStatusTone } from './task-utils'
import { TaskPlanningPanel } from './TaskPlanningPanel'

export function TaskDetailPage() {
  const t = useT()
  const navigate = useNavigate()
  const { taskId } = useParams()
  const task = useTask(taskId ?? null)
  const agents = useAgents(false)
  const sessions = useSessions(false)
  const groups = useGroups()
  const taskSessions = useTaskSessions(taskId ?? null)
  const turns = useTaskTurns(taskId ?? null)
  const deliveries = useTaskDeliveries(taskId ?? null)

  if (task.isLoading || !task.data) {
    return (
      <div className="flex h-full items-center justify-center">
        <LoadingBlock />
      </div>
    )
  }

  const entry = task.data
  const sessionById = new Map((sessions.data ?? []).map((session) => [session.id, session]))
  const agentNameById = new Map((agents.data ?? []).map((agent) => [agent.id, agent.name]))
  const linkedGroups = (groups.data ?? []).filter((group) => group.task_id === entry.id)
  const participantSessions = (taskSessions.data ?? [])
    .map((id) => sessionById.get(id))
    .filter((session): session is Session => Boolean(session))
  const ownerSession = entry.owner_session_id ? sessionById.get(entry.owner_session_id) ?? null : null
  const verdict = linkedGroups.find((group) => group.progress?.verdict)?.progress?.verdict ?? null

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-[1180px] flex-col gap-4 px-[var(--page-pad)] py-5">
        <PageHeader
          title={entry.title}
          description={entry.id}
          actions={
            <Button variant="ghost" size="sm" onClick={() => navigate(-1)}>
              <ArrowLeft size={13} /> {t('common.back')}
            </Button>
          }
        />

        <Panel className="flex flex-col gap-4 px-4 py-4">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={taskStatusTone(entry.status)}>{t(`status.${entry.status || 'idle'}`)}</Badge>
            {ownerSession ? (
              <Badge variant="neutral">
                {t('tasks.detail.owner', { owner: ownerSession.name })}
              </Badge>
            ) : null}
            <Badge variant="accent">
              {t('tasks.detail.progress', { percent: taskPercent(entry) })}
            </Badge>
            {verdict ? (
              <Badge variant={verdict === 'accepted' ? 'success' : 'danger'}>
                {t(`group.verdict.${verdict}`)}
              </Badge>
            ) : null}
          </div>

          {entry.goal ? (
            <div>
              <SectionTitle hint={t('tasks.detail.goal')}>{t('console.detail.goal')}</SectionTitle>
              <p className="mt-1.5 text-[13px] leading-relaxed text-fg">{entry.goal}</p>
            </div>
          ) : null}

          {entry.progress?.recovery_reason ? (
            <p className="rounded-md border border-warning/40 bg-warning-dim px-2.5 py-1.5 text-[11px] text-warning">
              {t('tasks.detail.recoveryReason', { reason: String(entry.progress.recovery_reason) })}
            </p>
          ) : null}
          {entry.progress?.budget_block_reason ? (
            <p className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger">
              {String(entry.progress.budget_block_reason)}
            </p>
          ) : null}
        </Panel>

        <TaskPlanningPanel
          taskId={entry.id}
          sessionIds={participantSessions.map((session) => session.id)}
          ownerSessionId={entry.owner_session_id}
          sessionNameById={new Map((sessions.data ?? []).map((session) => [session.id, session.name]))}
        />

        <div className="grid gap-4 lg:grid-cols-2">
          {/* Execution members */}
          <Panel className="flex flex-col gap-3 px-4 py-4">
            <SectionTitle hint={tasksHint(t, participantSessions.length)}>
              <UsersRound size={14} className="mr-1 inline" />
              {t('tasks.section.participants', { count: participantSessions.length })}
            </SectionTitle>
            {participantSessions.length === 0 ? (
              <p className="text-[12px] text-fg-subtle">{t('common.none')}</p>
            ) : (
              <ul className="flex flex-col gap-1.5">
                {participantSessions.map((session) => (
                  <li key={session.id} className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-2 text-[12px] text-fg">
                      <span className="size-2 rounded-full" style={{ backgroundColor: avatarTone(session.name) }} />
                      {session.name}
                      {session.agent_id ? <span className="text-fg-subtle">({agentNameById.get(session.agent_id)})</span> : null}
                    </span>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => navigate(`/workbench/${session.id}`)}
                      aria-label={t('console.openSession')}
                    >
                      <FolderOpen size={12} />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </Panel>

          {/* Linked groups & sessions */}
          <Panel className="flex flex-col gap-3 px-4 py-4">
            <SectionTitle hint={t('console.detail.groupHint')}>
              <UsersRound size={14} className="mr-1 inline" />
              {t('console.detail.linkedGroups')}
            </SectionTitle>
            {linkedGroups.length === 0 ? (
              <p className="text-[12px] text-fg-subtle">{t('common.none')}</p>
            ) : (
              <ul className="flex flex-col gap-1.5">
                {linkedGroups.map((group) => (
                  <li key={group.id} className="flex items-center justify-between gap-2">
                    <span className="text-[12px] text-fg">{group.name}</span>
                    <Badge variant="neutral" className="text-[10px]">
                      {t(`status.${group.status || 'idle'}`)}
                    </Badge>
                  </li>
                ))}
              </ul>
            )}
            <div className="mt-2 border-t border-border pt-3">
              <SectionTitle hint={t('console.detail.sessionHint')}>
                <FolderOpen size={14} className="mr-1 inline" />
                {t('console.detail.sessions', { count: participantSessions.length })}
              </SectionTitle>
              {ownerSession ? (
                <p className="text-[12px] text-fg">
                  {ownerSession.name}
                  <span className="ml-2 text-[10px] text-fg-subtle">
                    {ownerSession.created_at ? formatTime(ownerSession.created_at) : ''}
                  </span>
                </p>
              ) : (
                <p className="text-[12px] text-fg-subtle">{t('common.none')}</p>
              )}
            </div>
          </Panel>

          {/* Execution history */}
          <Panel className="flex flex-col gap-3 px-4 py-4">
            <SectionTitle hint={t('console.detail.historyHint')}>
              <History size={14} className="mr-1 inline" />
              {t('tasks.section.turns', { count: turns.data?.length ?? 0 })}
            </SectionTitle>
            {(turns.data ?? []).length === 0 ? (
              <p className="text-[12px] text-fg-subtle">{t('common.none')}</p>
            ) : (
              <ol className="flex flex-col gap-1.5">
                {(turns.data ?? []).slice(0, 10).map((turn) => (
                  <li key={String(turn.id)} className="flex items-center justify-between gap-2 text-[11px] text-fg-subtle">
                    <span className="truncate">
                      {String(turn.id)} ﾷ {String(turn.status)}
                    </span>
                    <span>{String(turn.created_at ?? '')}</span>
                  </li>
                ))}
              </ol>
            )}
          </Panel>

          {/* Deliverables */}
          <Panel className="flex flex-col gap-3 px-4 py-4">
            <SectionTitle hint={t('console.detail.deliveriesHint')}>
              <CheckCircle2 size={14} className="mr-1 inline" />
              {t('tasks.section.deliveries', { count: deliveries.data?.length ?? 0 })}
            </SectionTitle>
            {(deliveries.data ?? []).length === 0 ? (
              <p className="text-[12px] text-fg-subtle">{t('common.none')}</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {(deliveries.data ?? []).map((delivery) => (
                  <li
                    key={String(delivery.id ?? delivery.delivery_id)}
                    className="rounded-lg border border-border bg-surface-2 px-3 py-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-[12px] font-medium text-fg">
                        {String(delivery.title ?? delivery.id ?? t('console.delivery.untitled'))}
                      </span>
                      <Badge
                        variant={
                          delivery.status === 'completed' || delivery.status === 'accepted'
                            ? 'success'
                            : delivery.status === 'failed' || delivery.status === 'rejected'
                              ? 'danger'
                              : 'warning'
                        }
                        className="text-[10px]"
                      >
                        {String(delivery.status ?? 'unknown')}
                      </Badge>
                    </div>
                    {typeof delivery.summary === 'string' && delivery.summary ? (
                      <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-fg-muted">
                        {delivery.summary}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
      </div>
    </div>
  )
}

function tasksHint(t: ReturnType<typeof useT>, count: number): string {
  return t('console.detail.membersHint', { count })
}

const AVATAR_TONES = ['#c8f26b', '#6ea8fe', '#f0a05a', '#d78be0', '#7fd4c8', '#e08b8b']

function avatarTone(name: string): string {
  let hash = 0
  for (let i = 0; i < name.length; i++) hash = name.charCodeAt(i) + ((hash << 5) - hash)
  return AVATAR_TONES[Math.abs(hash) % AVATAR_TONES.length]
}