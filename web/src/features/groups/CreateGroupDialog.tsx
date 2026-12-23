import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk, useAgents } from '../../api/queries'
import type { Group } from '../../api/types'
import { useT } from '../../lib/i18n'
import { cn } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { Checkbox } from '../../components/ui/checkbox'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog'
import { Input } from '../../components/ui/input'
import { DEFAULT_GROUP_HANDOFF, unwrapCreatedGroup } from './group-utils'
import {
  BudgetFields,
  EMPTY_BUDGET_FIELDS,
  budgetPayload,
  type BudgetFieldValues,
} from '../topology/BudgetFields'

export function CreateGroupDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: (group: Group) => void
}) {
  const t = useT()
  const queryClient = useQueryClient()
  const agents = useAgents(false)
  const pushToast = useAppStore((state) => state.pushToast)
  const [name, setName] = useState('')
  const [objective, setObjective] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [maxRounds, setMaxRounds] = useState('0')
  const [retryLimit, setRetryLimit] = useState('5')
  const [handoff, setHandoff] = useState<'task' | 'message'>(DEFAULT_GROUP_HANDOFF)
  const [selected, setSelected] = useState<string[]>([])
  const [seats, setSeats] = useState<Record<string, 'worker' | 'reviewer_a' | 'reviewer_b'>>({})
  const [budgetValues, setBudgetValues] = useState<BudgetFieldValues>(EMPTY_BUDGET_FIELDS)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const available = (agents.data ?? []).filter((agent) => !agent.archived)
  const toggle = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]))
    setSeats((prev) => {
      const next = { ...prev }
      if (id in next) delete next[id]
      return next
    })
  }

  const seatOptions: Array<'worker' | 'reviewer_a' | 'reviewer_b'> = ['worker', 'reviewer_a', 'reviewer_b']
  const seatFor = (agentId: string, agentMode?: string) =>
    agentMode === 'chat_reviewer'
      ? agentId in seats ? seats[agentId] : 'worker'
      : seats[agentId] ?? 'worker'

  const reset = () => {
    setName('')
    setObjective('')
    setWorkspace('')
    setMaxRounds('0')
    setRetryLimit('5')
    setHandoff(DEFAULT_GROUP_HANDOFF)
    setSelected([])
    setSeats({})
    setBudgetValues(EMPTY_BUDGET_FIELDS)
    setError(null)
  }

  const submit = async () => {
    const trimmedName = name.trim()
    if (!trimmedName) {
      setError(t('group.dialog.name') + ' — ' + t('common.required'))
      return
    }
    if (selected.length < 2) {
      setError(t('group.dialog.needTwo'))
      return
    }
    const seatMap: Record<string, 'worker' | 'reviewer_a' | 'reviewer_b'> = {}
    for (const agentId of selected) {
      const agent = available.find((item) => item.id === agentId)
      const seat = seatFor(agentId, agent?.execution_mode)
      seatMap[agentId] = seat
    }
    const aCount = selected.filter((id) => seatMap[id] === 'reviewer_a').length
    const bCount = selected.filter((id) => seatMap[id] === 'reviewer_b').length
    const workerCount = selected.filter((id) => seatMap[id] === 'worker').length
    if (aCount > 1 || bCount > 1) {
      setError(t('group.dialog.seatDuplicate'))
      return
    }
    if (aCount !== bCount) {
      setError(t('group.dialog.seatPairRequired'))
      return
    }
    if (workerCount < 1) {
      setError(t('group.dialog.workerRequired'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      // 身份位必须由人工在前端选择；后端只接受已持久化的 Chat Reviewer 槽位。
      const roles = Object.fromEntries(
        selected.map((agentId) => [agentId, seatMap[agentId]]),
      )
      const budget = budgetPayload(budgetValues)
      const created = await api.createGroup({
        name: trimmedName,
        objective: objective.trim(),
        member_agent_ids: selected,
        roles,
        workspace_path: workspace.trim() || null,
        max_rounds: Math.max(0, Number.parseInt(maxRounds, 10) || 0),
        retry_limit: Math.max(0, Math.min(100, Number.parseInt(retryLimit, 10) || 0)),
        handoff,
        ...(Object.keys(budget).length > 0 ? { budget } : {}),
      })
      const group = unwrapCreatedGroup(created)
      await queryClient.invalidateQueries({ queryKey: qk.groups })
      pushToast({ kind: 'success', title: t('group.toast.created') })
      reset()
      onOpenChange(false)
      onCreated(group)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!busy) onOpenChange(next)
      }}
    >
      <DialogContent className="w-[min(640px,calc(100vw-40px))]">
        <DialogHeader>
          <DialogTitle>{t('group.dialog.create.title')}</DialogTitle>
          <DialogDescription>{t('group.dialog.create.desc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="flex flex-col gap-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.name')}</span>
              <Input
                autoFocus
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder={t('group.dialog.name')}
                spellCheck={false}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.maxRounds')}</span>
              <Input
                type="number"
                min={0}
                value={maxRounds}
                onChange={(event) => setMaxRounds(event.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.retryLimit')}</span>
              <Input
                type="number"
                min={0}
                max={100}
                value={retryLimit}
                onChange={(event) => setRetryLimit(event.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.handoff')}</span>
              <select
                value={handoff}
                onChange={(event) =>
                  setHandoff(event.target.value === 'message' ? 'message' : 'task')
                }
                className="h-8 rounded-lg border border-border bg-surface-2 px-2 text-[var(--font-size-base)] text-fg focus:border-[var(--border-focus)] focus:outline-none"
              >
                <option value="message">{t('group.dialog.handoffMessage')}</option>
                <option value="task">{t('group.dialog.handoffTask')}</option>
              </select>
            </label>
          </div>
          <label className="flex flex-col gap-1.5">
            <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.objective')}</span>
            <textarea
              value={objective}
              onChange={(event) => setObjective(event.target.value)}
              rows={3}
              placeholder={t('group.dialog.objective')}
              className="min-h-[72px] w-full resize-y rounded-lg border border-border bg-surface-2 px-3 py-2 text-[var(--font-size-base)] text-fg placeholder:text-fg-subtle focus:border-[var(--border-focus)] focus:outline-none focus:ring-1 focus:ring-[var(--border-focus)]/40"
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.workspace')}</span>
            <Input
              value={workspace}
              onChange={(event) => setWorkspace(event.target.value)}
              placeholder="C:\\path\\to\\repo"
              spellCheck={false}
            />
          </label>
          <BudgetFields values={budgetValues} onChange={setBudgetValues} disabled={busy} />

          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.members')}</span>
              <span className="text-[10px] text-fg-subtle">{t('group.dialog.seatHint')}</span>
            </div>
            {available.length === 0 ? (
              <div className="rounded-lg border border-border bg-surface-2 px-3 py-2 text-[11px] text-fg-subtle">
                {t('group.members.none')}
              </div>
            ) : (
              <div className="max-h-56 overflow-y-auto rounded-lg border border-border">
                {available.map((agent) => {
                  const checked = selected.includes(agent.id)
                  return (
                    <label
                      key={agent.id}
                      className={cn(
                        'flex cursor-pointer items-center gap-3 border-b border-border/60 px-3 py-2 last:border-0',
                        checked ? 'bg-surface-2' : 'hover:bg-surface-2/60',
                      )}
                    >
                      <Checkbox checked={checked} onCheckedChange={() => toggle(agent.id)} />
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-center gap-2">
                          <span className="truncate text-[var(--font-size-sm)] text-fg">{agent.name}</span>
                          {agent.execution_mode === 'chat_reviewer' ? (
                            <Badge variant="outline">
                              {agent.reviewer_slot === 'reviewer_a' ? 'Reviewer A' : 'Reviewer B'}
                            </Badge>
                          ) : null}
                        </span>
                        {agent.description ? (
                          <span className="mt-0.5 block truncate text-[10px] text-fg-subtle">
                            {agent.description}
                          </span>
                        ) : null}
                      </span>
                      {checked ? (
                        <select
                          aria-label={t('group.dialog.seat')}
                          value={seatFor(agent.id, agent.execution_mode)}
                          disabled={agent.execution_mode === 'chat_reviewer'}
                          onChange={(event) =>
                            setSeats((prev) => ({ ...prev, [agent.id]: event.target.value as typeof prev[string] }))
                          }
                          className="h-8 rounded-lg border border-border bg-surface-2 px-2 text-[11px] text-fg focus:border-[var(--border-focus)] focus:outline-none"
                        >
                          {seatOptions.map((seat) => (
                            <option key={seat} value={seat}>
                              {t(`group.dialog.seat.${seat}`)}
                            </option>
                          ))}
                        </select>
                      ) : null}
                    </label>
                  )
                })}
              </div>
            )}
            {selected.length > 0 && selected.length < 2 ? (
              <span className="text-[11px] text-warning">{t('group.dialog.needTwo')}</span>
            ) : null}
          </div>

          {error ? (
            <div className="rounded-md border border-danger/40 bg-danger-dim px-3 py-2 text-[var(--font-size-sm)] text-danger">
              {error}
            </div>
          ) : null}
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={busy}>
            {t('common.cancel')}
          </Button>
          <Button
            onClick={() => void submit()}
            disabled={busy || !name.trim() || selected.length < 2}
          >
            {busy ? t('common.saving') : t('group.dialog.create')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
