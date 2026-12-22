import { Users, Sparkles, ArrowRight } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { useGroups } from '../../api/queries'
import { useAgentTaskMap } from '../../app/shell/agent-task-map'
import { useT } from '../../lib/i18n'
import { useAppStore } from '../../stores/app'
import { cn } from '../../lib/utils'
import { Button } from '../../components/ui/button'
import { Textarea } from '../../components/ui/input'

type TargetKind = 'agent' | 'group' | null

export function CreateTaskDock() {
  const t = useT()
  const navigate = useNavigate()
  const pushToast = useAppStore((state) => state.pushToast)
  const queryClient = useQueryClient()
  const groupsQuery = useGroups()
  const { agents } = useAgentTaskMap()
  const [goal, setGoal] = useState('')
  const [targetKind, setTargetKind] = useState<TargetKind>(null)
  const [targetId, setTargetId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const apiAgents = useMemo(
    () => agents.filter((entry) => (entry.agent.adapter_type ?? 'pydantic_ai') === 'pydantic_ai'),
    [agents],
  )
  const agentItems = useMemo(() => apiAgents.map((entry) => entry.agent), [apiAgents])
  const groupItems = groupsQuery.data ?? []
  const agentById = useMemo(
    () => new Map(apiAgents.map((entry) => [entry.agent.id, entry])),
    [apiAgents],
  )
  const selectedAgent = targetId ? agentById.get(targetId) : undefined

  const createWithAgent = async () => {
    if (!targetId || busy) return
    const agent = agentItems.find((item) => item.id === targetId)
    if (!agent) return
    const goalText = goal.trim()
    if (!goalText) {
      setError(t('console.create.goalRequired'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const session = await api.createSession({
        name: goalText.slice(0, 60),
        agent_id: agent.id,
        model_config_id: agent.model_config_id || null,
        workspace_path: agent.default_workspace || null,
      })
      const task = await api.createTask({
        title: goalText.split('\n')[0].slice(0, 80) || agent.name,
        goal: goalText,
        owner_session_id: session.id,
        session_ids: [session.id],
      })
      await queryClient.invalidateQueries({ queryKey: ['tasks'] })
      await queryClient.invalidateQueries({ queryKey: ['sessions'] })
      pushToast({ kind: 'success', title: t('console.create.toast'), detail: task.title })
      setGoal('')
      navigate(`/tasks/${task.id}`)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const createWithGroup = () => {
    if (!targetId) return
    navigate(`/groups/${targetId}`)
  }

  const disabled = !targetKind || !targetId || busy

  return (
    <section className="panel flex flex-col gap-4 px-4 py-4 lg:flex-row lg:items-start">
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <div className="flex items-center gap-2">
          <Sparkles size={15} className="text-accent" />
          <h2 className="text-[15px] font-semibold text-fg">{t('console.create.title')}</h2>
        </div>
        <Textarea
          value={goal}
          onChange={(event) => setGoal(event.target.value)}
          placeholder={t('console.create.placeholder')}
          className="min-h-[76px] text-[13px] leading-relaxed"
          aria-label={t('console.create.goalLabel')}
        />
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-lg border border-border bg-surface-2 p-0.5">
            {(
              [
                ['agent', t('console.target.agent')],
                ['group', t('console.target.group')],
              ] as [TargetKind, string][]
            ).map(([kind, label]) => (
              <button
                key={kind}
                type="button"
                onClick={() => {
                  setTargetKind(kind)
                  setTargetId('')
                }}
                className={cn(
                  'flex items-center gap-1.5 rounded-md px-3 py-1 text-[12px] font-medium transition-colors',
                  targetKind === kind
                    ? 'bg-surface-3 text-fg'
                    : 'text-fg-muted hover:text-fg',
                )}
                aria-pressed={targetKind === kind}
              >
                {kind === 'agent' ? <Users size={12} /> : <Users size={12} />}
                {label}
              </button>
            ))}
          </div>

          <select
            value={targetKind && targetId ? `${targetKind}:${targetId}` : ''}
            onChange={(event) => {
              const [kind, id] = event.target.value.split(':')
              setTargetKind(kind as TargetKind)
              setTargetId(id)
            }}
            className="h-8 max-w-[220px] rounded-lg border border-border bg-surface-2 px-2 text-[12px] text-fg outline-none focus:border-border-strong"
            aria-label={t('console.target.selectLabel')}
          >
            <option value="">{t('console.target.selectPlaceholder')}</option>
            {targetKind === 'agent'
              ? agentItems
                  .filter((agent) => !agent.archived)
                  .map((agent) => (
                    <option key={agent.id} value={`agent:${agent.id}`}>
                      {agent.name} ﾷ {agent.role || t('console.target.noRole')}
                    </option>
                  ))
              : groupItems
                  .filter((group) => group.status !== 'archived')
                  .map((group) => <option key={group.id} value={`group:${group.id}`}>{group.name}</option>)}
          </select>

          <Button size="sm" disabled={disabled} onClick={() => void (targetKind === 'group' ? createWithGroup() : createWithAgent())}>
            {busy ? t('common.saving') : t('console.create.submit')}
            <ArrowRight size={13} />
          </Button>
        </div>
        {error ? <p className="text-[11px] text-danger">{error}</p> : null}
        {targetKind === 'group' ? (
          <p className="text-[11px] text-fg-subtle">{t('console.create.groupHint')}</p>
        ) : null}
        {selectedAgent ? (
          <p className="text-[11px] text-fg-subtle">
            {t('console.create.willUse', {
              agent: selectedAgent.agent.name,
              role: selectedAgent.agent.role || t('console.target.noRole'),
            })}
          </p>
        ) : null}
      </div>

      <div className="flex shrink-0 flex-col gap-2 lg:w-[280px]">
        <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-fg-subtle">
          {t('console.availableAgents')}
        </p>
        <div className="flex max-h-[180px] flex-col gap-1 overflow-y-auto pr-1">
          {apiAgents.length === 0 ? (
            <p className="text-[11px] text-fg-subtle">{t('console.noAgents')}</p>
          ) : (
            apiAgents.slice(0, 12).map((entry) => {
              const active = targetKind === 'agent' && targetId === entry.agent.id
              return (
                <button
                  key={entry.agent.id}
                  type="button"
                  onClick={() => {
                    setTargetKind('agent')
                    setTargetId(entry.agent.id)
                  }}
                  className={cn(
                    'flex items-center gap-2.5 rounded-lg border px-2.5 py-1.5 text-left transition-colors',
                    active
                      ? 'border-[var(--accent-border)] bg-accent-dim'
                      : 'border-border bg-surface-1 hover:border-border-strong hover:bg-surface-2',
                  )}
                  aria-pressed={active}
                >
                  <span
                    className={cn(
                      'flex size-7 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold',
                      avatarColor(entry.agent.name),
                      entry.status === 'running' ? 'ring-2 ring-success/40' : '',
                    )}
                  >
                    {entry.agent.name.slice(0, 1).toUpperCase()}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[12px] font-medium text-fg">
                      {entry.agent.name}
                    </span>
                    <span className="block truncate text-[10px] text-fg-subtle">
                      {entry.agent.role || t('console.target.noRole')}
                    </span>
                  </span>
                  <span
                    className={cn(
                      'size-2 shrink-0 rounded-full',
                      entry.status === 'running'
                        ? 'bg-success'
                        : entry.status === 'paused' || entry.status === 'waiting_approval'
                          ? 'bg-warning'
                          : entry.status === 'failed'
                            ? 'bg-danger'
                            : 'bg-fg-subtle',
                    )}
                  />
                </button>
              )
            })
          )}
        </div>
      </div>
    </section>
  )
}

const AVATAR_COLORS = [
  'bg-green-500/30 text-green-300',
  'bg-blue-500/30 text-blue-300',
  'bg-purple-500/30 text-purple-300',
  'bg-orange-500/30 text-orange-300',
  'bg-pink-500/30 text-pink-300',
  'bg-cyan-500/30 text-cyan-300',
]

function avatarColor(name: string): string {
  let hash = 0
  for (let i = 0; i < name.length; i++) hash = name.charCodeAt(i) + ((hash << 5) - hash)
  return AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length]
}