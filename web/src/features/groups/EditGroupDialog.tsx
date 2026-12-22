import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk } from '../../api/queries'
import type { Group } from '../../api/types'
import { useT } from '../../lib/i18n'
import { useAppStore } from '../../stores/app'
import { Button } from '../../components/ui/button'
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
import { Switch } from '../../components/ui/switch'
import {
  normalizeMemberIntent,
  serializeMemberIntent,
  validateMemberIntent,
  type NormalizedMemberIntent,
} from './group-utils'

type MemberRow = {
  session_id: string
  name: string
  role: string
  intent: NormalizedMemberIntent
  read: boolean
  write: boolean
  terminal: boolean
  dangerous: boolean
  stageRole: string
  modelSupportsThinking: boolean | null
}

type IntentFieldKey = 'role' | 'goal' | 'scope' | 'done_criteria' | 'handoff_rule'

/** 群组范围内人工定义的工具执行能力与成员分工（26 + 结构化意图）。 */
function memberRows(group: Group): MemberRow[] {
  const base = group.members ?? []
  return base
    .filter((member) => member.role !== 'user')
    .map((member) => {
      const policy = member.tool_policy as
        | {
          permissions?: Record<string, boolean>
          allow?: string[]
          deny?: string[]
          stage_roles?: { role?: string; default?: string; roles?: string[] }
        }
        | null
        | undefined
      const permissions = policy?.permissions ?? {}
      const stageRoles = policy?.stage_roles ?? {}
      const stageRole = String(
        stageRoles.role || stageRoles.default || (stageRoles.roles ?? [])[0] || '',
      ).toLowerCase()
      return {
        session_id: member.session_id,
        name: member.name || member.session_id,
        role: member.role,
        intent: normalizeMemberIntent(member.member_intent),
        read: Boolean(permissions.read),
        write: Boolean(permissions.write),
        terminal: Boolean(permissions.terminal),
        dangerous: Boolean(permissions.dangerous),
        stageRole,
        modelSupportsThinking:
          member.model_supports_thinking === true
            ? true
            : member.model_supports_thinking === false
              ? false
              : null,
      }
    })
}

export function EditGroupDialog({
  group,
  running,
  onOpenChange,
}: {
  group: Group
  running: boolean
  onOpenChange: (open: boolean) => void
}) {
  const t = useT()
  const queryClient = useQueryClient()
  const pushToast = useAppStore((state) => state.pushToast)
  const [name, setName] = useState(group.name)
  const [objective, setObjective] = useState(group.objective ?? '')
  const [workspace, setWorkspace] = useState(group.workspace_path ?? '')
  const [maxRounds, setMaxRounds] = useState(String(group.max_rounds ?? 0))
  const [retryLimit, setRetryLimit] = useState(String(group.retry_limit ?? 5))
  const [autoRelay, setAutoRelay] = useState(Boolean(group.auto_relay))
  const [rows, setRows] = useState<MemberRow[]>(() => memberRows(group))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!name.trim()) {
      setError(t('group.dialog.name') + ' — ' + t('common.required'))
      return
    }
    // P1：对象形态的结构化意图必须同时填写 goal 与 done_criteria；
    // 只有 goal 时 serializeMemberIntent 仍回退 legacy 字符串（兼容）。
    for (const row of rows) {
      const problem = validateMemberIntent(row.intent)
      if (problem === 'goal') {
        setError(t('group.dialog.intent.invalid.goal', { name: row.name }))
        return
      }
      if (problem === 'done_criteria') {
        setError(t('group.dialog.intent.invalid.done', { name: row.name }))
        return
      }
    }
    setBusy(true)
    setError(null)
    try {
      await api.updateGroup(group.id, {
        name: name.trim(),
        objective: objective.trim(),
        max_rounds: Math.max(0, Number.parseInt(maxRounds, 10) || 0),
        retry_limit: Math.max(0, Math.min(100, Number.parseInt(retryLimit, 10) || 0)),
        auto_relay: autoRelay,
      })
      // F-05：共享工作区修改（后端 set_group_workspace 同步成员会话）。
      if (!running && workspace.trim() !== (group.workspace_path ?? '').trim()) {
        await api.groupWorkspace(group.id, workspace.trim() || null)
      }
      // 26 + 结构化意图：成员分工（legacy 纯文本或 {role, goal, scope, done_criteria,
      // handoff_rule} 对象；只有目标时回退为字符串提交，保持向后兼容）。
      // 总是提交当前编辑结果，清空最后一条意图时也能真正清空后端记录。
      if (rows.length > 0) {
        const intents: Record<string, string | import('../../api/types').MemberIntent> = {}
        for (const row of rows) {
          const value = serializeMemberIntent(row.intent)
          if (value !== null) intents[row.session_id] = value
        }
        await api.setMemberIntents(group.id, intents)
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: qk.groups }),
        queryClient.invalidateQueries({ queryKey: qk.group(group.id) }),
        queryClient.invalidateQueries({ queryKey: qk.groupProgress(group.id) }),
      ])
      pushToast({ kind: 'success', title: t('toast.saved') })
      onOpenChange(false)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  /** 26：保存某成员在群组范围内的工具执行能力（可放大、仅群组内生效）。 */
  const savePolicy = async (row: MemberRow) => {
    setBusy(true)
    setError(null)
    try {
      await api.setMemberPolicy(group.id, row.session_id, {
        permissions: {
          read: row.read,
          write: row.write,
          terminal: row.terminal,
          dangerous: row.dangerous,
        },
        // stage_roles 是群组内只读/角色元数据；阶段级 reviewer/verifier 绑定仍由阶段计划决定。
        stage_roles: {
          role: row.stageRole,
          default: '',
          roles: row.stageRole ? [row.stageRole] : [],
        },
      })
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: qk.group(group.id) }),
        queryClient.invalidateQueries({ queryKey: qk.groupProgress(group.id) }),
      ])
      pushToast({ kind: 'success', title: t('toast.saved') })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const updateIntentField = (sessionId: string, key: IntentFieldKey, value: string) => {
    setRows((prev) =>
      prev.map((item) =>
        item.session_id === sessionId
          ? { ...item, intent: { ...item.intent, [key]: value } }
          : item,
      ),
    )
  }

  const updateThinking = (sessionId: string, checked: boolean) => {
    setRows((prev) =>
      prev.map((item) =>
        item.session_id === sessionId
          ? { ...item, intent: { ...item.intent, thinking: checked ? 'high' : 'off' } }
          : item,
      ),
    )
  }

  const intentPlaceholder: Record<IntentFieldKey, string> = {
    role: t('group.dialog.member.intent.role.placeholder'),
    goal: t('group.dialog.member.intent.placeholder'),
    scope: t('group.dialog.member.intent.scope.placeholder'),
    done_criteria: t('group.dialog.member.intent.done.placeholder'),
    handoff_rule: t('group.dialog.member.intent.handoff.placeholder'),
  }

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!busy) onOpenChange(next)
      }}
    >
      <DialogContent className="w-[min(680px,calc(100vw-40px))]">
        <DialogHeader>
          <DialogTitle>{t('group.dialog.edit.title')}</DialogTitle>
          <DialogDescription>{t('group.dialog.edit.desc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="flex flex-col gap-4">
          <label className="flex flex-col gap-1.5">
            <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.name')}</span>
            <Input value={name} onChange={(event) => setName(event.target.value)} disabled={running} />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.objective')}</span>
            <textarea
              value={objective}
              onChange={(event) => setObjective(event.target.value)}
              rows={3}
              className="min-h-[72px] w-full resize-y rounded-lg border border-border bg-surface-2 px-3 py-2 text-[var(--font-size-base)] text-fg placeholder:text-fg-subtle focus:border-[var(--border-focus)] focus:outline-none focus:ring-1 focus:ring-[var(--border-focus)]/40"
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-[11px] font-medium text-fg-muted">
              {t('group.dialog.workspace')}
            </span>
            <Input
              value={workspace}
              onChange={(event) => setWorkspace(event.target.value)}
              placeholder="C:\\path\\to\\repo"
              spellCheck={false}
              disabled={running || busy}
            />
            <span className="text-[10px] text-fg-subtle">{t('group.dialog.workspaceEditHint')}</span>
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.maxRounds')}</span>
              <Input
                type="number"
                min={0}
                value={maxRounds}
                onChange={(event) => setMaxRounds(event.target.value)}
                disabled={running}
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
                disabled={running}
              />
            </label>
            <div className="flex flex-col gap-1.5">
              <span className="text-[11px] font-medium text-fg-muted">{t('group.dialog.autoRelay')}</span>
              <div className="flex h-[var(--control-h)] items-center gap-2 rounded-lg border border-border bg-surface-2 px-3">
                <Switch
                  checked={autoRelay}
                  onCheckedChange={setAutoRelay}
                  disabled={running}
                  aria-label={t('group.dialog.autoRelay')}
                />
                <span className="text-[11px] text-fg-subtle">{t('group.dialog.autoRelayHint')}</span>
              </div>
            </div>
          </div>
          {running ? (
            <div className="rounded-md border border-warning/35 bg-warning-dim px-3 py-2 text-[11px] text-fg-muted">
              {t('group.dialog.edit.desc')}
            </div>
          ) : null}
          {/* 26：群组人工定义的成员分工 + 群组范围内的工具执行能力 */}
          {!running && rows.length > 0 ? (
            <div className="flex flex-col gap-3 rounded-lg border border-border p-3">
              <span className="text-[11px] font-medium text-fg-muted">
                {t('group.dialog.member.intent.title')}
              </span>
              <div className="flex flex-col gap-3">
                {rows.map((row) => (
                  <div key={row.session_id} className="flex flex-col gap-2 rounded-md border border-border/70 p-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-medium text-fg-muted">
                        {row.name}（{t('group.member.role.' + row.role)}）
                      </span>
                      <div className="flex flex-wrap items-center gap-2">
                        {([
                          ['read', 'read'],
                          ['write', 'write'],
                          ['terminal', 'terminal'],
                          ['dangerous', 'dangerous'],
                        ] as const).map(([key, label]) => (
                          <label
                            key={key}
                            className="flex items-center gap-1 text-[10px] text-fg-muted"
                          >
                            <Switch
                              checked={row[key]}
                              onCheckedChange={(checked) =>
                                setRows((prev) =>
                                  prev.map((item) =>
                                    item.session_id === row.session_id
                                      ? { ...item, [key]: checked }
                                      : item,
                                  ),
                                )
                              }
                              aria-label={t('group.dialog.member.perm.' + label)}
                            />
                            {t('group.dialog.member.perm.' + label)}
                          </label>
                        ))}
                        <label className="flex items-center gap-1 text-[10px] text-fg-muted">
                          <span>{t('group.dialog.member.stageRole')}</span>
                          <select
                            aria-label={t('group.dialog.member.stageRole')}
                            className="h-7 rounded-md border border-border bg-surface-2 px-1.5 text-[10px] text-fg"
                            value={row.stageRole}
                            onChange={(event) =>
                              setRows((prev) =>
                                prev.map((item) =>
                                  item.session_id === row.session_id
                                    ? { ...item, stageRole: event.target.value }
                                    : item,
                                ),
                              )
                            }
                          >
                            <option value="">{t('group.dialog.member.stageRole.none')}</option>
                            <option value="producer">{t('group.dialog.member.stageRole.producer')}</option>
                            <option value="reviewer">{t('group.dialog.member.stageRole.reviewer')}</option>
                            <option value="verifier">{t('group.dialog.member.stageRole.verifier')}</option>
                            <option value="auditor">{t('group.dialog.member.stageRole.auditor')}</option>
                          </select>
                        </label>
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={busy}
                          onClick={() => void savePolicy(row)}
                        >
                          {t('group.dialog.member.savePolicy')}
                        </Button>
                      </div>
                    </div>
                    <label className="flex flex-col gap-1">
                      <span className="text-[10px] font-medium text-fg-subtle">
                        {t('group.dialog.member.intent.role')}
                      </span>
                      <Input
                        value={row.intent.role}
                        onChange={(event) =>
                          updateIntentField(row.session_id, 'role', event.target.value)
                        }
                        placeholder={intentPlaceholder.role}
                        aria-label={t('group.dialog.member.intent.role')}
                        data-testid={`member-intent-role-${row.session_id}`}
                      />
                    </label>
                    <label
                      className="flex items-center gap-2 text-[10px] text-fg-muted"
                      title={
                        row.modelSupportsThinking === null
                          ? t('group.dialog.member.thinking.unavailable')
                          : row.modelSupportsThinking === false
                            ? t('group.dialog.member.thinking.unsupported')
                            : undefined
                      }
                    >
                      <Switch
                        checked={row.intent.thinking === 'high'}
                        disabled={row.modelSupportsThinking !== true}
                        onCheckedChange={(checked) => updateThinking(row.session_id, checked)}
                        aria-label={t('group.dialog.member.thinking.label')}
                        data-testid={`member-thinking-${row.session_id}`}
                      />
                      <span>{t('group.dialog.member.thinking.label')}</span>
                      {row.modelSupportsThinking !== true ? (
                        <span className="text-fg-subtle">
                          ·{' '}
                          {row.modelSupportsThinking === null
                            ? t('group.dialog.member.thinking.unavailable')
                            : t('group.dialog.member.thinking.unsupported')}
                        </span>
                      ) : null}
                    </label>
                    <label className="flex flex-col gap-1">
                      <span className="text-[10px] font-medium text-fg-subtle">
                        {t('group.dialog.member.intent.goal')}
                      </span>
                      <Input
                        value={row.intent.goal}
                        onChange={(event) =>
                          updateIntentField(row.session_id, 'goal', event.target.value)
                        }
                        placeholder={intentPlaceholder.goal}
                        aria-label={t('group.dialog.member.intent.goal')}
                      />
                    </label>
                    <div className="grid gap-2 sm:grid-cols-2">
                      <label className="flex flex-col gap-1">
                        <span className="text-[10px] font-medium text-fg-subtle">
                          {t('group.dialog.member.intent.scope')}
                        </span>
                        <Input
                          value={row.intent.scope}
                          onChange={(event) =>
                            updateIntentField(row.session_id, 'scope', event.target.value)
                          }
                          placeholder={intentPlaceholder.scope}
                          aria-label={t('group.dialog.member.intent.scope')}
                        />
                      </label>
                      <label className="flex flex-col gap-1">
                        <span className="text-[10px] font-medium text-fg-subtle">
                          {t('group.dialog.member.intent.handoff')}
                        </span>
                        <Input
                          value={row.intent.handoff_rule}
                          onChange={(event) =>
                            updateIntentField(row.session_id, 'handoff_rule', event.target.value)
                          }
                          placeholder={intentPlaceholder.handoff_rule}
                          aria-label={t('group.dialog.member.intent.handoff')}
                        />
                      </label>
                    </div>
                    <label className="flex flex-col gap-1">
                      <span className="text-[10px] font-medium text-fg-subtle">
                        {t('group.dialog.member.intent.done')}
                      </span>
                      <Input
                        value={row.intent.done_criteria}
                        onChange={(event) =>
                          updateIntentField(row.session_id, 'done_criteria', event.target.value)
                        }
                        placeholder={intentPlaceholder.done_criteria}
                        aria-label={t('group.dialog.member.intent.done')}
                      />
                    </label>
                  </div>
                ))}
              </div>
              <p className="text-[10px] text-fg-subtle">
                {t('group.dialog.member.policy.hint')}
                {' '}
                {t('group.dialog.member.stageRole.hint')}
              </p>
            </div>
          ) : null}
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
          <Button onClick={() => void submit()} disabled={busy || !name.trim()}>
            {busy ? t('common.saving') : t('common.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
