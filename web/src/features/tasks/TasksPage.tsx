import { useMemo, useState } from 'react'
import { ClipboardList, Pause, Play, Plus, Square } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api } from '../../api/endpoints'
import {
  qk,
  useBudgetRequests,
  useExecutionControl,
  useRecovery,
  useRecoveryActions,
  useRecoveryEffects,
  useSessions,
  useTaskBudget,
  useTaskBudgetEvents,
  useTaskDeliveries,
  useTaskSessions,
  useTaskTurns,
  useTaskUsage,
  useTasks,
  useVerifications,
} from '../../api/queries'
import type { BudgetRequest, ExecutionControlStatus, Task, TaskBudgetSnapshot } from '../../api/types'
import { useT } from '../../lib/i18n'
import { useAppStore } from '../../stores/app'
import { cn } from '../../lib/utils'
import { Badge, toneForStatus } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { Checkbox } from '../../components/ui/checkbox'
import { EmptyState } from '../../components/ui/empty-state'
import { Field, Input, Textarea } from '../../components/ui/input'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../../components/ui/tabs'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../components/ui/select'
import { ConfirmDialog } from '../groups/ConfirmDialog'
import {
  effectLine,
  formatNumber,
  hasBudgetLimits,
  isSettledEffect,
  riskyEffectCount,
  taskPercent,
  taskStatusTone,
} from './task-utils'

export function TasksPage() {
  const t = useT()
  const [tab, setTab] = useState<'tasks' | 'recovery'>('tasks')
  const consoleData = useTaskConsole()
  const counts = consoleData.counts
  const [createOpen, setCreateOpen] = useState(false)

  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-[var(--page-pad)] py-3">
        <div className="min-w-0">
          <h1 className="truncate text-[var(--font-size-2xl)] font-semibold tracking-[-0.01em] text-fg">
            {t('tasks.title')}
          </h1>
          <p className="mt-0.5 text-[var(--font-size-sm)] text-fg-muted">
            {t('tasks.subtitle', {
              tasks: counts.total,
              recovery: counts.recovery,
              uncertain: counts.uncertain,
            })}
          </p>
        </div>
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus size={13} /> {t('tasks.create.title')}
        </Button>
      </header>
      <Tabs
        value={tab}
        onValueChange={(value) => setTab(value as 'tasks' | 'recovery')}
        className="flex min-h-0 flex-1 flex-col gap-3 px-[var(--page-pad)] py-3"
      >
        <div className="flex flex-wrap items-center gap-3">
          <Stat label={t('tasks.statTotal')} value={counts.total} />
          <Stat label={t('tasks.statRunning')} value={counts.running} tone="accent" />
          <Stat label={t('tasks.statPaused')} value={counts.paused} tone="warning" />
          <Stat
            label={t('tasks.statBlocked')}
            value={counts.blocked}
            tone={counts.blocked > 0 ? 'danger' : undefined}
          />
        </div>
        <TabsList>
          <TabsTrigger value="tasks">{t('tasks.tab.tasks')}</TabsTrigger>
          <TabsTrigger value="recovery">
            {t('tasks.tab.recovery', {
              count: counts.recovery + counts.uncertain + counts.verification,
            })}
          </TabsTrigger>
        </TabsList>
        <TabsContent value="tasks" className="min-h-0 flex-1">
          <TasksTab />
        </TabsContent>
        <TabsContent value="recovery" className="min-h-0 flex-1">
          <RecoveryTab />
        </TabsContent>
      </Tabs>
      <CreateTaskDialog open={createOpen} onOpenChange={setCreateOpen} />
    </div>
  )
}

function CreateTaskDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const t = useT()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const sessions = useSessions(true)
  const [title, setTitle] = useState('')
  const [goal, setGoal] = useState('')
  const [ownerSessionId, setOwnerSessionId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const reset = () => {
    setTitle('')
    setGoal('')
    setOwnerSessionId('')
    setError(null)
  }

  const submit = async () => {
    if (!title.trim()) {
      setError(t('tasks.create.titleRequired'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const task = await api.createTask({
        title: title.trim(),
        goal: goal.trim(),
        owner_session_id: ownerSessionId || null,
        session_ids: ownerSessionId ? [ownerSessionId] : [],
      })
      await queryClient.invalidateQueries({ queryKey: ['tasks'] })
      reset()
      onOpenChange(false)
      navigate(`/tasks/${task.id}`)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!busy) { onOpenChange(next); if (!next) reset() } }}>
      <DialogContent className="w-[min(560px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>{t('tasks.create.title')}</DialogTitle>
          <DialogDescription>{t('tasks.create.desc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          {error ? <p className="text-[11px] text-danger">{error}</p> : null}
          <Field label={t('tasks.create.name')}>
            <Input autoFocus value={title} onChange={(e) => setTitle(e.target.value)} />
          </Field>
          <Field label={t('tasks.create.goal')}>
            <Textarea rows={4} value={goal} onChange={(e) => setGoal(e.target.value)} />
          </Field>
          <Field label={t('tasks.create.owner')} hint={t('tasks.create.ownerHint')}>
            <Select value={ownerSessionId || undefined} onValueChange={setOwnerSessionId}>
              <SelectTrigger>
                <SelectValue placeholder={t('tasks.create.ownerPlaceholder')} />
              </SelectTrigger>
              <SelectContent>
                {(sessions.data ?? []).map((session) => (
                  <SelectItem key={session.id} value={session.id}>
                    {session.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={() => { onOpenChange(false); reset() }} disabled={busy}>
            {t('common.cancel')}
          </Button>
          <Button onClick={() => void submit()} disabled={busy || !title.trim()}>
            {busy ? t('common.saving') : t('tasks.create.submit')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function useTaskConsole() {
  const tasks = useTasks()
  const recovery = useRecovery()
  const verifications = useVerifications()
  const sessions = useSessions(true)
  const queryClient = useQueryClient()

  const tasksData = tasks.data ?? []
  const recoveryData = recovery.data ?? { tasks: [], uncertain: [] }
  const sessionsById = useMemo(
    () => new Map(sessions.data?.map((session) => [session.id, session.name]) ?? []),
    [sessions.data],
  )
  const ownerName = (id: string | null | undefined) => (id ? sessionsById.get(id) ?? id : '—')

  const counts = {
    total: tasksData.length,
    running: tasksData.filter((task) => task.status === 'running').length,
    paused: tasksData.filter((task) => task.status === 'paused').length,
    blocked: tasksData.filter((task) => task.progress?.budget_blocked === true).length,
    recovery: recoveryData.tasks.length,
    uncertain: recoveryData.uncertain.length,
    verification: verifications.data?.length ?? 0,
  }

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ['tasks'] })
    await queryClient.invalidateQueries({ queryKey: qk.recovery })
    await queryClient.invalidateQueries({ queryKey: qk.verifications })
  }

  const resumeTask = async (taskId: string, budgetAction?: string | null, percent = 50) => {
    await api.resumeTask(taskId, budgetAction, percent)
    await refresh()
  }

  return {
    tasksData,
    recoveryTasks: recoveryData.tasks,
    uncertain: recoveryData.uncertain,
    verificationData: verifications.data ?? [],
    ownerName,
    counts,
    queryClient,
    refresh,
    resumeTask,
  }
}

function TasksTab() {
  const t = useT()
  const consoleData = useTaskConsole()
  const { tasksData, ownerName, refresh, resumeTask, queryClient } = consoleData
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirmAction, setConfirmAction] = useState<'cancel' | null>(null)
  const [budgetId, setBudgetId] = useState<string | null>(null)
  const [budgetBusyId, setBudgetBusyId] = useState<string | null>(null)
  const pushToast = useAppStore((state) => state.pushToast)

  const decideBudget = async (req: BudgetRequest, decision: 'approve' | 'reject') => {
    const taskId = effectiveSelectedId
    if (!taskId || budgetBusyId) return
    setBudgetBusyId(req.id)
    try {
      if (decision === 'approve') {
        await api.approveBudgetRequest(taskId, req.id, {
          approved_budget: req.requested_budget,
          reason: 'approved',
        })
      } else {
        await api.rejectBudgetRequest(taskId, req.id, { reason: 'rejected' })
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['budget-requests', taskId] }),
        queryClient.invalidateQueries({ queryKey: ['execution-control', taskId] }),
        queryClient.invalidateQueries({ queryKey: qk.taskBudget(taskId) }),
      ])
    } catch (err) {
      pushToast({
        kind: 'error',
        title: t('tasks.budget.decideFailed'),
        detail: err instanceof Error ? err.message : String(err),
      })
    } finally {
      setBudgetBusyId(null)
    }
  }

  const effectiveSelectedId =
    selectedId ?? tasksData.find(hasBudgetLimits)?.id ?? tasksData[0]?.id ?? null

  const budget = useTaskBudget(effectiveSelectedId)
  const usage = useTaskUsage(effectiveSelectedId)
  const turns = useTaskTurns(effectiveSelectedId)
  const executionControl = useExecutionControl(effectiveSelectedId)
  const budgetRequests = useBudgetRequests(effectiveSelectedId)
  const deliveries = useTaskDeliveries(effectiveSelectedId)
  const budgetEvents = useTaskBudgetEvents(effectiveSelectedId)
  const taskSessions = useTaskSessions(effectiveSelectedId)

  const act = async (action: 'pause' | 'cancel') => {
    const id = effectiveSelectedId
    if (!id || busy) return
    setBusy(true)
    try {
      if (action === 'pause') await api.pauseTask(id)
      else await api.cancelTask(id)
      await refresh()
    } finally {
      setBusy(false)
    }
  }

  if (tasksData.length === 0) {
    return (
      <EmptyState
        icon={<ClipboardList />}
        title={t('tasks.empty.title')}
        hint={t('tasks.empty.hint')}
      />
    )
  }

  return (
    <div className="flex min-h-[420px] gap-3">
      <div className="flex w-2/5 shrink-0 flex-col gap-1.5 overflow-y-auto">
        {tasksData.map((task) => (
          <button
            key={task.id}
            type="button"
            onClick={() => setSelectedId(task.id)}
            className={cn(
              'flex items-center gap-2 rounded-lg border px-3 py-2 text-left transition-colors',
              task.id === effectiveSelectedId
                ? 'border-[var(--accent-border)] bg-accent-dim'
                : 'border-border bg-surface-1 hover:border-border-strong',
            )}
          >
            <span className={cn('size-2 shrink-0 rounded-full', dot(taskStatusTone(task.status)))} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium text-fg">{task.title}</span>
              {task.goal ? (
                <span className="block truncate text-[10px] text-fg-subtle">{task.goal}</span>
              ) : null}
            </span>
            {task.progress?.budget_blocked ? (
              <Badge variant="danger" className="px-1.5 py-0 text-[10px]">
                {t('tasks.list.budget')}
              </Badge>
            ) : null}
            <Badge variant={toneForStatus(task.status)} className="px-1.5 py-0 text-[10px]">
              {task.status}
            </Badge>
          </button>
        ))}
      </div>

      <section className="panel min-w-0 flex-1 overflow-y-auto p-4">
        {effectiveSelectedId ? (
          <TaskDetail
            task={tasksData.find((task) => task.id === effectiveSelectedId)!}
            ownerName={ownerName(tasksData.find((task) => task.id === effectiveSelectedId)?.owner_session_id)}
            budget={budget.data}
            usage={usage.data}
            turns={turns.data ?? []}
            deliveries={deliveries.data ?? []}
            budgetEvents={budgetEvents.data ?? []}
            participants={taskSessions.data ?? []}
            busy={busy}
            onPause={() => void act('pause')}
            onResume={() => effectiveSelectedId && void resumeTask(effectiveSelectedId)}
            onResumeBudget={() => setBudgetId(effectiveSelectedId)}
            onCancel={() => setConfirmAction('cancel')}
            controlStatus={executionControl.data ?? undefined}
            budgetRequests={budgetRequests.data ?? []}
            onResumeControl={() => effectiveSelectedId && void api.resumeTaskControl(effectiveSelectedId, { resume_reason: 'user_resume' }).then(refresh)}
            budgetBusyId={budgetBusyId}
            onApprove={(req) => void decideBudget(req, 'approve')}
            onReject={(req) => void decideBudget(req, 'reject')}
          />
        ) : (
          <p className="text-xs text-fg-subtle">{t('tasks.detail.select')}</p>
        )}
      </section>

      <ConfirmDialog
        open={confirmAction === 'cancel'}
        title={t('tasks.confirm.cancelTitle')}
        description={t('tasks.confirm.cancelDesc')}
        confirmLabel={t('tasks.action.cancel')}
        busy={busy}
        onConfirm={() => {
          setConfirmAction(null)
          void act('cancel')
        }}
        onOpenChange={(open) => {
          if (!open) setConfirmAction(null)
        }}
      />

      <BudgetRecoveryDialog
        taskId={budgetId}
        blocked={budget.data?.budget_status === 'exhausted'}
        onClose={() => setBudgetId(null)}
        onConfirm={(action, percent) => {
          if (budgetId) void resumeTask(budgetId, action, percent)
          setBudgetId(null)
        }}
      />
    </div>
  )
}

function TaskDetail({
  task,
  ownerName,
  budget,
  usage,
  turns,
  deliveries,
  budgetEvents,
  participants,
  controlStatus,
  budgetRequests,
  busy,
  onPause,
  onResume,
  onResumeBudget,
  onResumeControl,
  budgetBusyId,
  onApprove,
  onReject,
  onCancel,
}: {
  task: Task
  ownerName: string
  budget: TaskBudgetSnapshot | null | undefined
  usage: Record<string, unknown> | null | undefined
  turns: Array<Record<string, unknown>>
  deliveries: Array<Record<string, unknown>>
  budgetEvents: Array<Record<string, unknown>>
  participants: string[]
  busy: boolean
  onPause: () => void
  onResume: () => void
  onResumeBudget: () => void
  onCancel: () => void
  controlStatus: ExecutionControlStatus | null | undefined
  budgetRequests: BudgetRequest[]
  budgetBusyId: string | null
  onResumeControl: () => void
  onApprove: (req: BudgetRequest) => void
  onReject: (req: BudgetRequest) => void
}) {
  const t = useT()
  const paused = task.status === 'paused'
  const terminal = task.status === 'completed' || task.status === 'cancelled'
  return (
    <div className="flex flex-col gap-3">
      <div>
        <h2 className="text-sm font-semibold text-fg">{task.title}</h2>
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
          <Badge variant={taskStatusTone(task.status)}>{task.status}</Badge>
          {budget?.budget_status === 'exhausted' ? <Badge variant="danger">{t('tasks.detail.blocked')}</Badge> : null}
          <Badge variant="neutral">{t('tasks.detail.owner', { owner: ownerName })}</Badge>
          <Badge variant="accent">
            {t('tasks.detail.progress', { percent: taskPercent(task) })}
          </Badge>
        </div>
        <p className="mt-1 font-mono text-[10px] text-fg-subtle">{task.id}</p>
      </div>

      {task.goal ? (
        <div>
          <h3 className="text-xs font-semibold text-fg-muted">{t('tasks.detail.goal')}</h3>
          <p className="mt-0.5 text-xs leading-relaxed text-fg">{task.goal}</p>
        </div>
      ) : null}
      {task.progress?.recovery_reason ? (
        <p className="rounded-md border border-warning/40 bg-warning-dim px-2.5 py-1.5 text-[11px] text-warning">
          {t('tasks.detail.recoveryReason', { reason: String(task.progress.recovery_reason) })}
        </p>
      ) : null}
      {task.progress?.budget_block_reason ? (
        <p className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger">
          {String(task.progress.budget_block_reason)}
        </p>
      ) : null}

      <Section title={t('tasks.section.budget')}>
        <BudgetRows budget={budget} />
      </Section>
      <Section title={t('tasks.section.usage')}>
        <UsageRows usage={usage} />
      </Section>
      <Section title={t('tasks.section.participants', { count: participants.length })}>
        {participants.length === 0 ? (
          <Muted>—</Muted>
        ) : (
          participants.map((id) => (
            <p key={id} className="truncate text-[11px] text-fg-subtle">
              {id}
            </p>
          ))
        )}
      </Section>
      <Section title={t('tasks.section.constraints', { count: Object.keys(task.constraints ?? {}).length })}>
        <DetailRows data={task.constraints} />
      </Section>
      <Section title={t('tasks.section.acceptance', { count: Object.keys(task.acceptance ?? {}).length })}>
        <DetailRows data={task.acceptance} />
      </Section>
      <Section title={t('tasks.section.turns', { count: turns.length })}>
        {turns.slice(0, 6).map((turn) => (
          <p key={String(turn.id)} className="truncate text-[11px] text-fg-subtle">
            {String(turn.id)} · {String(turn.status)}
          </p>
        ))}
      </Section>
      <Section title={t('tasks.section.deliveries', { count: deliveries.length })}>
        {deliveries.slice(0, 6).map((delivery) => (
          <p key={String(delivery.id)} className="truncate text-[11px] text-fg-subtle">
            {String(delivery.id)} · {String(delivery.status)}
          </p>
        ))}
      </Section>
      <Section title={t('tasks.section.budgetEvents', { count: budgetEvents.length })}>
        {budgetEvents.slice(0, 6).map((event, index) => (
          <p key={index} className="truncate text-[11px] text-fg-subtle">
            {String(event.kind ?? event.action)} · {String(event.created_at ?? '')}
          </p>
        ))}
      </Section>

      {/* Execution Control Plane */}
      <Section title={t('tasks.section.executionControl')}>
        {controlStatus ? (
          <div className="flex flex-col gap-2">
            <div className="flex items-center gap-2">
              <Badge variant={controlStatus.control_status === 'paused_budget' ? 'warning' : controlStatus.control_status === 'paused_review' ? 'warning' : 'success'}>
                {controlStatus.control_status ?? t('tasks.execution.running')}
              </Badge>
              {controlStatus.pause_reason ? (
                <span className="text-[11px] text-fg-subtle">{controlStatus.pause_reason}</span>
              ) : null}
            </div>
            {controlStatus.checkpoint ? (
              <div className="rounded-lg border border-border bg-surface-2 p-2">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-medium text-fg">
                    {t('tasks.execution.checkpoint', { id: controlStatus.checkpoint.checkpoint_id })}
                  </span>
                  <span className="text-fg-subtle">
                    {controlStatus.checkpoint.reason} ﾷ {controlStatus.checkpoint.recovery_status}
                  </span>
                </div>
                <div className="mt-1 text-[10px] text-fg-subtle">
                  {controlStatus.checkpoint.created_at}
                </div>
              </div>
            ) : null}
            {controlStatus.resumable ? (
              <Button size="sm" onClick={() => void onResumeControl()}>
                <Play size={13} /> {t('tasks.execution.resume')}
              </Button>
            ) : null}
          </div>
        ) : (
          <Muted>{t('tasks.execution.noControl')}</Muted>
        )}
      </Section>

      {/* Budget Requests */}
      <Section title={t('tasks.section.budgetRequests', { count: budgetRequests.length })}>
        {budgetRequests.length === 0 ? (
          <Muted>{t('common.none')}</Muted>
        ) : (
          budgetRequests.slice(0, 5).map((req) => (
            <div key={req.id} className="rounded-lg border border-border bg-surface-2 p-2">
              <div className="flex items-center justify-between text-[11px]">
                <span className="font-medium text-fg">
                  {req.requested_budget ? Object.entries(req.requested_budget).map(([k, v]) => `${k}:${v}`).join(', ') : ''}
                </span>
                <Badge variant={req.decision === 'approve' ? 'success' : req.decision === 'reject' || req.decision === 'deny' ? 'danger' : 'neutral'}>
                  {req.decision}
                </Badge>
              </div>
              <div className="mt-1 text-[10px] text-fg-subtle">{req.reason}</div>
              {req.decision === 'pending' ? (
                <div className="mt-2 flex gap-1">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={budgetBusyId !== null}
                    onClick={() => void onApprove(req)}
                  >
                    {t('tasks.execution.approve')}
                  </Button>
                  <Button
                    size="sm"
                    variant="danger-ghost"
                    disabled={budgetBusyId !== null}
                    onClick={() => void onReject(req)}
                  >
                    {t('tasks.execution.reject')}
                  </Button>
                </div>
              ) : null}
            </div>
          ))
        )}
      </Section>

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="secondary" disabled={busy || paused} onClick={onPause}>
          <Pause size={13} /> {t('tasks.action.pause')}
        </Button>
        <Button
          disabled={busy || terminal}
          onClick={budget?.budget_status === 'exhausted' ? onResumeBudget : onResume}
        >
          <Play size={13} /> {t('tasks.action.resume')}
        </Button>
        <Button
          variant="danger-ghost"
          disabled={busy || task.status === 'cancelled'}
          onClick={onCancel}
        >
          <Square size={13} /> {t('tasks.action.cancel')}
        </Button>
      </div>
    </div>
  )
}

function BudgetRows({ budget }: { budget: TaskBudgetSnapshot | null | undefined }) {
  const t = useT()
  if (!budget) return <Muted>{t('tasks.budget.unavailable')}</Muted>
  // 新 DTO（dimensions）或旧 DTO（limits/usage）均兼容
  const dims = Object.entries(budget.dimensions ?? {})
  if (dims.length === 0) return <Muted>{t('tasks.budget.none')}</Muted>
  const statusTone = budget.budget_status === 'exhausted' ? 'danger' : budget.budget_status === 'warning' ? 'warning' : 'success'
  return (
    <div className="flex flex-col gap-2">
      {dims.map(([key, dim]) => {
        const percent = Math.round((dim.consumed / Math.max(1, dim.hard_cap)) * 100)
        return (
          <div key={key}>
            <div className="flex items-baseline justify-between text-[11px]">
              <span className="text-fg-muted">{budgetLabel(t, key)}</span>
              <span className="text-fg-subtle">
                {formatNumber(dim.consumed)} / {formatNumber(dim.hard_cap)} {dim.unit}
              </span>
            </div>
            <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-3">
              <div
                className={cn('h-full rounded-full', percent >= 100 ? 'bg-danger' : percent >= 80 ? 'bg-warning' : 'bg-accent')}
                style={{ width: `${percent}%` }}
              />
            </div>
          </div>
        )
      })}
      <p className={cn('text-[11px]', statusTone === 'danger' ? 'text-danger' : statusTone === 'warning' ? 'text-warning' : 'text-success')}>
        {t('tasks.budget.status', { status: budget.budget_status })}
      </p>
    </div>
  )
}

function UsageRows({ usage }: { usage: Record<string, unknown> | null | undefined }) {
  const t = useT()
  if (!usage) return <Muted>{t('tasks.usage.unavailable')}</Muted>
  return (
    <div className="flex flex-col gap-1 text-[11px] text-fg-subtle">
      <p>
        {t('tasks.usage.turns', {
          turns: formatNumber(usage.turn_count),
          calls: formatNumber(usage.model_calls),
        })}
      </p>
      <p>
        {t('tasks.usage.line2', {
          tokens: formatNumber(usage.total_tokens),
          tools: formatNumber(usage.tool_calls),
          deliveries: formatNumber(usage.delivery_count),
        })}
      </p>
    </div>
  )
}

function DetailRows({ data }: { data: Record<string, unknown> | null | undefined }) {
  const entries = Object.entries(data ?? {})
  if (entries.length === 0) return <Muted>—</Muted>
  return (
    <div className="flex flex-col gap-0.5">
      {entries.map(([key, value]) => (
        <p key={key} className="truncate text-[11px] text-fg-subtle">
          {key}：{String(value).replace(/\n/g, ' ')}
        </p>
      ))}
    </div>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5">
      <h3 className="text-xs font-semibold text-fg-muted">{title}</h3>
      {children}
    </section>
  )
}

function Muted({ children }: { children: React.ReactNode }) {
  return <p className="text-[11px] text-fg-subtle">{children}</p>
}

function dot(tone: string): string {
  switch (tone) {
    case 'accent':
      return 'bg-accent'
    case 'success':
      return 'bg-success'
    case 'warning':
      return 'bg-warning'
    case 'danger':
      return 'bg-danger'
    default:
      return 'bg-fg-subtle'
  }
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string
  value: number
  tone?: 'accent' | 'warning' | 'danger'
}) {
  return (
    <div className="min-w-[92px] rounded-lg border border-border bg-surface-1 px-3 py-2">
      <div className="text-[10px] text-fg-subtle">{label}</div>
      <div
        className={cn(
          'mt-0.5 text-lg font-semibold',
          tone === 'accent' && 'text-accent',
          tone === 'warning' && 'text-warning',
          tone === 'danger' && 'text-danger',
        )}
      >
        {value}
      </div>
    </div>
  )
}

function RecoveryTab() {
  const t = useT()
  const consoleData = useTaskConsole()
  const { recoveryTasks, uncertain, verificationData, queryClient, resumeTask } = consoleData
  const [selectedDeliveryId, setSelectedDeliveryId] = useState<string | null>(null)
  const [force, setForce] = useState(false)
  const [busy, setBusy] = useState(false)
  const [confirmAction, setConfirmAction] = useState<'requeue' | null>(null)

  const firstUncertainId = uncertain[0]?.id ? String(uncertain[0].id) : null
  const selectedId = selectedDeliveryId ?? firstUncertainId
  const actions = useRecoveryActions(selectedId)
  const effects = useRecoveryEffects(selectedId)
  const effectsData = effects.data ?? []
  const actionsData = actions.data ?? []

  const resolve = async (action: 'requeue' | 'accept' | 'discard') => {
    if (!selectedId || busy) return
    setBusy(true)
    try {
      await api.resolveDelivery(
        selectedId,
        action,
        action === 'discard' ? t('tasks.uncertain.discardNote') : undefined,
        force,
      )
      setForce(false)
      await queryClient.invalidateQueries({ queryKey: qk.recovery })
      await queryClient.invalidateQueries({ queryKey: ['recovery-actions', selectedId] })
      await queryClient.invalidateQueries({ queryKey: ['recovery-effects', selectedId] })
    } finally {
      setBusy(false)
    }
  }

  const resolveVerification = async (turnId: string, status: string) => {
    setBusy(true)
    try {
      await api.resolveVerification(turnId, status)
      await queryClient.invalidateQueries({ queryKey: qk.verifications })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-[420px] gap-3 md:grid-cols-3">
      <section className="flex min-h-0 flex-col gap-2 overflow-y-auto">
        <h2 className="text-xs font-semibold text-fg">{t('tasks.recovery.title')}</h2>
        {recoveryTasks.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('tasks.recovery.empty')}</p>
        ) : (
          recoveryTasks.map((task) => (
            <div key={String(task.id)} className="rounded-lg border border-border bg-surface-1 p-2.5">
              <p className="truncate text-xs font-medium text-fg">{String(task.title ?? task.id)}</p>
              <p className="text-[10px] text-fg-subtle">{String(task.status ?? '')}</p>
              <div className="mt-2 flex items-center gap-1.5">
                <Button size="sm" disabled={busy} onClick={() => void resumeTask(String(task.id))}>
                  {t('tasks.recovery.resume')}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setSelectedDeliveryId(null)}>
                  {t('tasks.recovery.detail')}
                </Button>
              </div>
            </div>
          ))
        )}
      </section>

      <section className="flex min-h-0 flex-col gap-2 overflow-y-auto">
        <h2 className="text-xs font-semibold text-fg">{t('tasks.uncertain.title')}</h2>
        {uncertain.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('tasks.uncertain.empty')}</p>
        ) : (
          <>
            {uncertain.map((delivery) => {
              const id = String(delivery.id ?? '')
              return (
                <button
                  key={id}
                  type="button"
                  onClick={() => setSelectedDeliveryId(id)}
                  className={cn(
                    'rounded-lg border px-2.5 py-2 text-left transition-colors',
                    id === selectedId
                      ? 'border-[var(--accent-border)] bg-accent-dim'
                      : 'border-border bg-surface-1 hover:border-border-strong',
                  )}
                >
                  <span className="block truncate font-mono text-[10px] text-fg">{id}</span>
                  <span className="block truncate text-[10px] text-fg-subtle">
                    → {String(delivery.recipient_session_id ?? '')}
                  </span>
                  {delivery.error ? (
                    <span className="block truncate text-[10px] text-danger">
                      {String(delivery.error)}
                    </span>
                  ) : null}
                </button>
              )
            })}

            <div className="rounded-lg border border-border bg-surface-1 p-2.5">
              <h3 className="text-[11px] font-semibold text-fg-muted">
                {t('tasks.uncertain.effects', { count: effectsData.length })}
              </h3>
              {effectsData.length === 0 ? (
                <p className="text-[10px] text-fg-subtle">{t('tasks.uncertain.noEffects')}</p>
              ) : (
                <div className="flex flex-col gap-1">
                  {effectsData.slice(0, 5).map((effect, index) => (
                    <p
                      key={index}
                      className={cn(
                        'truncate text-[10px]',
                        isSettledEffect(effect.status) ? 'text-fg-subtle' : 'text-danger',
                      )}
                    >
                      {effectLine(effect)}
                    </p>
                  ))}
                  {riskyEffectCount(effectsData) > 0 ? (
                    <p className="text-[10px] text-danger">
                      {t('tasks.uncertain.risky', { count: riskyEffectCount(effectsData) })}
                    </p>
                  ) : null}
                </div>
              )}
            </div>

            <label className="flex items-center gap-2 rounded-lg border border-border bg-surface-1 px-2.5 py-2 text-[11px] text-fg-muted">
              <Checkbox
                checked={force}
                onCheckedChange={(checked) => setForce(checked === true)}
              />
              {t('tasks.uncertain.force')}
            </label>

            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="secondary"
                className="flex-1"
                disabled={busy || !selectedId}
                onClick={() => setConfirmAction('requeue')}
              >
                {t('tasks.uncertain.requeue')}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                className="flex-1"
                disabled={busy || !selectedId}
                onClick={() => void resolve('accept')}
              >
                {t('tasks.uncertain.accept')}
              </Button>
              <Button
                size="sm"
                variant="danger-ghost"
                className="flex-1"
                disabled={busy || !selectedId}
                onClick={() => void resolve('discard')}
              >
                {t('tasks.uncertain.discard')}
              </Button>
            </div>

            {actionsData.length > 0 ? (
              <p className="line-clamp-4 whitespace-pre-line text-[10px] text-fg-subtle">
                {actionsData
                  .map(
                    (action) =>
                      `${String(action.created_at ?? '')} · ${String(action.action)} · ${String(action.before_status ?? '')}→${String(action.after_status ?? '')}`,
                  )
                  .join('\n')}
              </p>
            ) : null}
          </>
        )}
      </section>

      <section className="flex min-h-0 flex-col gap-2 overflow-y-auto">
        <h2 className="text-xs font-semibold text-fg">{t('tasks.verify.title')}</h2>
        {verificationData.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('tasks.verify.empty')}</p>
        ) : (
          verificationData.map((row) => {
            const turnId = String(row.turn_id ?? '')
            return (
              <div key={turnId} className="rounded-lg border border-border bg-surface-1 p-2.5">
                <p className="truncate font-mono text-[10px] text-fg">{turnId}</p>
                <p className="mt-0.5 line-clamp-2 text-[10px] text-fg-subtle">{String(row.reason ?? '')}</p>
                <div className="mt-2 flex flex-wrap gap-1">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => void resolveVerification(turnId, 'confirmed_done')}
                  >
                    {t('tasks.verify.done')}
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => void resolveVerification(turnId, 'confirmed_not_done')}
                  >
                    {t('tasks.verify.notDone')}
                  </Button>
                  <Button
                    size="sm"
                    variant="danger-ghost"
                    disabled={busy}
                    onClick={() => void resolveVerification(turnId, 'abandoned')}
                  >
                    {t('tasks.verify.abort')}
                  </Button>
                </div>
              </div>
            )
          })
        )}
      </section>

      <ConfirmDialog
        open={confirmAction === 'requeue'}
        title={t('tasks.confirm.requeueTitle')}
        description={requeueWarning(t, effectsData)}
        confirmLabel={t('tasks.uncertain.requeue')}
        busy={busy}
        onConfirm={() => {
          setConfirmAction(null)
          void resolve('requeue')
        }}
        onOpenChange={(open) => {
          if (!open) setConfirmAction(null)
        }}
      />
    </div>
  )
}

function requeueWarning(
  t: ReturnType<typeof useT>,
  effects: Array<Record<string, unknown>>,
): string {
  if (effects.length === 0) return t('tasks.confirm.noEffectsWarn')
  const risky = effects.filter((effect) => !isSettledEffect(effect.status))
  if (risky.length === 0) return t('tasks.confirm.allSettled', { count: effects.length })
  return t(
    'tasks.confirm.riskyWarn',
    {
      count: risky.length,
      tools: risky
        .map((effect) => `${String(effect.tool_name ?? '?')}(${String(effect.status ?? '?')})`)
        .join('、'),
    },
  )
}

function budgetLabel(t: ReturnType<typeof useT>, key: string): string {
  switch (key) {
    case 'max_tokens':
      return t('tasks.budget.token')
    case 'max_model_calls':
      return t('tasks.budget.modelCalls')
    case 'max_tool_calls':
      return t('tasks.budget.toolCalls')
    default:
      return t('tasks.budget.wall')
  }
}

function BudgetRecoveryDialog({
  taskId,
  blocked,
  onClose,
  onConfirm,
}: {
  taskId: string | null
  blocked: boolean
  onClose: () => void
  onConfirm: (action: string, percent: number) => void
}) {
  const t = useT()
  const [action, setAction] = useState('extend')
  const [percent, setPercent] = useState(50)
  if (!taskId || !blocked) return null
  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="w-[min(460px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>{t('tasks.budget.title')}</DialogTitle>
          <DialogDescription>{t('tasks.budget.desc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          <Field label={t('tasks.budget.action')}>
            <select
              className="h-[var(--control-h)] w-full rounded-lg border border-border bg-surface-2 px-3 text-[var(--font-size-base)] text-fg"
              value={action}
              onChange={(event) => setAction(event.target.value)}
            >
              <option value="extend">{t('tasks.budget.extend')}</option>
              <option value="remove">{t('tasks.budget.remove')}</option>
              <option value="cancel">{t('tasks.budget.cancel')}</option>
            </select>
          </Field>
          {action === 'extend' ? (
            <Field label={t('tasks.budget.percent')}>
              <select
                className="h-[var(--control-h)] w-full rounded-lg border border-border bg-surface-2 px-3 text-[var(--font-size-base)] text-fg"
                value={String(percent)}
                onChange={(event) => setPercent(Number(event.target.value))}
              >
                {[25, 50, 100, 200].map((value) => (
                  <option key={value} value={String(value)}>
                    {value}%
                  </option>
                ))}
              </select>
            </Field>
          ) : null}
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            {t('tasks.dialog.cancel')}
          </Button>
          <Button onClick={() => onConfirm(action, percent)}>{t('tasks.dialog.confirm')}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
