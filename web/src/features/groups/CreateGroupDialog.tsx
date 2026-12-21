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
import { DEFAULT_GROUP_HANDOFF } from './group-utils'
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
  const [budgetValues, setBudgetValues] = useState<BudgetFieldValues>(EMPTY_BUDGET_FIELDS)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const available = (agents.data ?? []).filter((agent) => !agent.archived)
  const toggle = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]))
  }

  const reset = () => {
    setName('')
    setObjective('')
    setWorkspace('')
    setMaxRounds('0')
    setRetryLimit('5')
    setHandoff(DEFAULT_GROUP_HANDOFF)
    setSelected([])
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
    setBusy(true)
    setError(null)
    try {
      // 入群成员都是可执行 Agent 员工（speaker）；真人用户不是 Agent，
      // 通过群组会话发言，消息作者使用真人身份——不得把首个员工映射为 user。
      const roles = Object.fromEntries(
        selected.map((agentId) => [agentId, 'speaker']),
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
      await queryClient.invalidateQueries({ queryKey: qk.groups })
      pushToast({ kind: 'success', title: t('group.toast.created') })
      reset()
      onOpenChange(false)
      onCreated(created)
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
              <span className="text-[10px] text-fg-subtle">{t('group.dialog.firstIsUser')}</span>
            </div>
            {available.length === 0 ? (
              <div className="rounded-lg border border-border bg-surface-2 px-3 py-2 text-[11px] text-fg-subtle">
                {t('group.members.none')}
              </div>
            ) : (
              <div className="max-h-56 overflow-y-auto rounded-lg border border-border">
                {available.map((agent) => {
                  const index = selected.indexOf(agent.id)
                  const checked = index >= 0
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
                        <span className="flex items-center gap-2">
                          <span className="truncate text-[var(--font-size-sm)] text-fg">{agent.name}</span>
                          {checked ? (
                            <Badge variant={index === 0 ? 'accent' : 'outline'}>
                              {index === 0 ? t('group.members.roleUser') : t('group.members.roleSpeaker')}
                            </Badge>
                          ) : null}
                        </span>
                        {agent.description ? (
                          <span className="mt-0.5 block truncate text-[10px] text-fg-subtle">
                            {agent.description}
                          </span>
                        ) : null}
                      </span>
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
