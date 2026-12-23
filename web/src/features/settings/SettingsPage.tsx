import { useMemo, useState } from 'react'
import { Archive, FlaskConical, PencilLine, Plus, Trash2, Upload } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import {
  qk,
  useAgents,
  useApiModels,
  useCodexAccounts,
  useGuardEvents,
  useGuardSettings,
  useHarnessTools,
  useModels,
  useSettings,
  useWebAccounts,
} from '../../api/queries'
import type { AgentProfile, ModelConfig } from '../../api/types'
import { useT } from '../../lib/i18n'
import { Badge } from '../../components/ui/badge'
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
import { Field, Input, Textarea } from '../../components/ui/input'
import { Switch } from '../../components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../../components/ui/tabs'
import {
  AGENT_MODE_PRESETS,
  AGENT_PERMISSION_KEYS,
  AGENT_ROLE_PRESETS,
  DEFAULT_AGENT_PERMISSIONS,
  REVIEWER_SLOT_PRESETS,
  GUARD_INT_LIMITS,
  formatJson,
  parseGuardPositiveInt,
  runtimeKeyLabel,
} from './settings-utils'
import { ContextManagerTab } from './ContextManagerTab'

export function SettingsPage() {
  const t = useT()
  const [tab, setTab] = useState<'models' | 'agents' | 'accounts' | 'context' | 'runtime'>('models')
  return (
    <div className="flex h-full flex-col">
      <header className="border-b border-border px-[var(--page-pad)] py-3">
        <h1 className="truncate text-[var(--font-size-2xl)] font-semibold tracking-[-0.01em] text-fg">
          {t('settings.title')}
        </h1>
        <p className="mt-0.5 text-[var(--font-size-sm)] text-fg-muted">{t('settings.hint')}</p>
      </header>
      <Tabs
        value={tab}
        onValueChange={(value) => setTab(value as typeof tab)}
        className="flex min-h-0 flex-1 flex-col gap-3 px-[var(--page-pad)] py-3"
      >
        <TabsList>
          <TabsTrigger value="models">{t('settings.tab.models')}</TabsTrigger>
          <TabsTrigger value="agents">{t('settings.tab.agents')}</TabsTrigger>
          <TabsTrigger value="accounts">{t('settings.tab.accounts')}</TabsTrigger>
          <TabsTrigger value="context">{t('settings.tab.context')}</TabsTrigger>
          <TabsTrigger value="runtime">{t('settings.tab.runtime')}</TabsTrigger>
        </TabsList>
        <TabsContent value="models" className="min-h-0 flex-1">
          <ModelsTab />
        </TabsContent>
        <TabsContent value="agents" className="min-h-0 flex-1">
          <AgentsTab />
        </TabsContent>
        <TabsContent value="accounts" className="min-h-0 flex-1">
          <AccountsTab />
        </TabsContent>
        <TabsContent value="context" className="min-h-0 flex-1">
          <ContextManagerTab />
        </TabsContent>
        <TabsContent value="runtime" className="min-h-0 flex-1">
          <RuntimeTab />
        </TabsContent>
      </Tabs>
    </div>
  )
}

export function ModelsTab() {
  const t = useT()
  const models = useModels(false)
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState<ModelConfig | null>(null)
  const [creating, setCreating] = useState(false)
  const [probeTarget, setProbeTarget] = useState<ModelConfig | null>(null)
  const [probeResult, setProbeResult] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const rows = models.data ?? []
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: qk.models(false) })
  }

  const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err))

  const toggleEnabled = async (model: ModelConfig) => {
    setActionError(null)
    try {
      await api.updateModel(model.id, { enabled: !model.enabled })
      refresh()
    } catch (err) {
      setActionError(t('settings.models.actionFailed', { message: errorText(err) }))
    }
  }

  const remove = async (model: ModelConfig) => {
    setActionError(null)
    try {
      await api.deleteModel(model.id)
      refresh()
    } catch (err) {
      const label = model.display_name || model.model_id || model.id
      setActionError(`${label}：${t('settings.models.actionFailed', { message: errorText(err) })}`)
    }
  }

  const probe = (model: ModelConfig) => {
    setProbeTarget(model)
    setProbeResult(null)
  }

  const runProbe = async (model: ModelConfig, apiKey: string) => {
    setProbeResult(null)
    try {
      const result = await api.probeModel({
        model: {
          display_name: model.display_name,
          provider: model.provider,
          base_url: model.base_url,
          model_id: model.model_id,
          context_limit: model.context_limit,
          max_output: model.max_output,
          timeout_s: model.timeout_s,
        },
        api_key: apiKey.trim() || undefined,
      })
      setProbeResult(
        result.ok
          ? t('settings.models.probeOk', { latency: String(result.latency_ms ?? '—') })
          : t('settings.models.probeFail', { error: String(result.error ?? '—') }),
      )
    } catch (err) {
      setProbeResult(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <p className="text-xs text-fg-subtle">
          {t('settings.models.count', { count: rows.length })}
        </p>
        <Button size="sm" onClick={() => setCreating(true)}>
          <Plus /> {t('settings.models.add')}
        </Button>
      </div>
      {actionError ? (
        <div
          role="alert"
          className="rounded-lg border border-danger/40 bg-danger-dim px-3 py-2 text-xs text-danger"
        >
          {actionError}
        </div>
      ) : null}
      {rows.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-fg-subtle">
          {t('settings.models.empty')}
        </p>
      ) : (
        rows.map((model) => (
          <div
            key={model.id}
            className="flex items-center gap-3 rounded-lg border border-border bg-surface-1 px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-xs font-medium text-fg">{model.display_name}</span>
                <Badge variant={model.enabled ? 'success' : 'neutral'}>
                  {model.enabled ? t('settings.models.enabled') : t('settings.models.disabled')}
                </Badge>
              </div>
              <p className="truncate text-[10px] text-fg-subtle">
                {model.provider} · {model.model_id}
              </p>
            </div>
            <Button size="sm" variant="ghost" onClick={() => probe(model)}>
              <FlaskConical size={13} /> {t('settings.models.probe')}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(model)} aria-label={t('settings.models.editTitle')}>
              <PencilLine size={13} />
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => void toggleEnabled(model)}
              aria-label={model.enabled ? t('settings.models.disable') : t('settings.models.enable')}
            >
              {model.enabled ? t('settings.models.disable') : t('settings.models.enable')}
            </Button>
            <Button size="sm" variant="danger-ghost" data-testid="delete-model" onClick={() => void remove(model)} aria-label={t('settings.delete')}>
              <Trash2 size={13} />
            </Button>
          </div>
        ))
      )}
      <ProbeDialog
        model={probeTarget}
        result={probeResult}
        onClose={() => setProbeTarget(null)}
        onConfirm={(apiKey) => {
          if (probeTarget) void runProbe(probeTarget, apiKey)
        }}
      />

      <ModelDialog
        key={`${creating ? 'open' : 'closed'}-new`}
        open={creating}
        model={null}
        onOpenChange={(open) => {
          setCreating(open)
          if (!open) setProbeResult(null)
        }}
        onSaved={() => {
          setCreating(false)
          refresh()
        }}
      />
      <ModelDialog
        key={editing ? `open-${editing.id}` : 'closed'}
        open={editing !== null}
        model={editing}
        onOpenChange={(open) => {
          setEditing(open ? editing : null)
          if (!open) setProbeResult(null)
        }}
        onSaved={() => {
          setEditing(null)
          refresh()
        }}
      />
    </div>
  )
}

function asObject(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? { ...(value as Record<string, unknown>) }
    : {}
}

export function ModelDialog({
  open,
  model,
  onOpenChange,
  onSaved,
}: {
  open: boolean
  model: ModelConfig | null
  onOpenChange: (open: boolean) => void
  onSaved: () => void
}) {
  const t = useT()
  const isEdit = model !== null
  const baseParams = asObject(model?.params)
  const baseCapabilities = asObject(model?.capabilities)
  const [supportsThinking, setSupportsThinking] = useState(
    baseCapabilities.supports_thinking === true,
  )
  const [displayName, setDisplayName] = useState(model?.display_name ?? '')
  const [provider, setProvider] = useState(model?.provider ?? 'openai')
  const [baseUrl, setBaseUrl] = useState(model?.base_url ?? '')
  const [modelId, setModelId] = useState(model?.model_id ?? '')
  const [contextLimit, setContextLimit] = useState(
    model?.context_limit ? String(model.context_limit) : '',
  )
  const [maxOutput, setMaxOutput] = useState(model?.max_output ? String(model.max_output) : '')
  const [timeoutS, setTimeoutS] = useState(model?.timeout_s ? String(model.timeout_s) : '')
  const [apiKey, setApiKey] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!displayName.trim() || !modelId.trim()) {
      setError(t('settings.models.required'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const params = { ...baseParams }
      const capabilities = { ...baseCapabilities, supports_thinking: supportsThinking }
      const body: Record<string, unknown> = {
        display_name: displayName.trim(),
        provider,
        base_url: baseUrl.trim(),
        model_id: modelId.trim(),
        context_limit: Number(contextLimit) || undefined,
        max_output: Number(maxOutput) || undefined,
        timeout_s: Number(timeoutS) || undefined,
        params,
        capabilities,
        api_key: apiKey.trim() || undefined,
        enabled: model?.enabled ?? true,
      }
      if (isEdit && model) {
        // api_key 留空表示不修改；params/capabilities 展开已有键再提交，避免丢未知项。
        await api.updateModel(model.id, {
          display_name: displayName.trim(),
          provider,
          base_url: baseUrl.trim(),
          model_id: modelId.trim(),
          context_limit: Number(contextLimit) || undefined,
          max_output: Number(maxOutput) || undefined,
          timeout_s: Number(timeoutS) || undefined,
          params,
          capabilities,
          enabled: model.enabled,
          ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        })
      } else {
        await api.saveModel(body)
      }
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(560px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>
            {isEdit ? t('settings.models.editTitle') : t('settings.models.addTitle')}
          </DialogTitle>
          <DialogDescription>
            {isEdit
              ? t('settings.models.editDesc')
              : t('settings.models.addDesc')}
          </DialogDescription>
        </DialogHeader>
        {error ? (
          <p className="mx-5 mt-2 rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-xs text-danger">
            {error}
          </p>
        ) : null}
        <DialogBody className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t('settings.models.displayName')}>
              <Input
                placeholder={t('settings.models.displayName')}
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
              />
            </Field>
            <Field label={t('settings.models.provider')}>
              <Input
                placeholder={t('settings.models.provider')}
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
              />
            </Field>
          </div>
          <Field label={t('settings.models.baseUrl')}>
            <Input
              placeholder="https://api.example.com/v1"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
            />
          </Field>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label={t('settings.models.modelId')}>
              <Input
                placeholder={t('settings.models.modelId')}
                value={modelId}
                onChange={(e) => setModelId(e.target.value)}
              />
            </Field>
            <Field label={t('settings.models.contextLimit')}>
              <Input
                inputMode="numeric"
                placeholder={t('settings.models.contextLimit')}
                value={contextLimit}
                onChange={(e) => setContextLimit(e.target.value)}
              />
            </Field>
            <Field label={t('settings.models.maxOutput')}>
              <Input
                inputMode="numeric"
                placeholder={t('settings.models.maxOutput')}
                value={maxOutput}
                onChange={(e) => setMaxOutput(e.target.value)}
              />
            </Field>
          </div>
          <Field label={t('settings.models.timeoutS')}>
            <Input
              inputMode="numeric"
              placeholder={t('settings.models.timeoutS')}
              value={timeoutS}
              onChange={(e) => setTimeoutS(e.target.value)}
            />
          </Field>
          <div className="flex flex-col gap-1">
            <label className="flex items-center gap-2 text-sm text-fg">
              <Switch
                checked={supportsThinking}
                onCheckedChange={setSupportsThinking}
                aria-label={t('settings.models.supportsThinking')}
                data-testid="model-supports-thinking"
              />
              <span>{t('settings.models.supportsThinking')}</span>
            </label>
            <p className="text-xs text-fg-subtle">
              {t('settings.models.supportsThinkingHint')}
            </p>
          </div>
          <Field
            label={t('settings.models.apiKey')}
            hint={isEdit ? t('settings.models.apiKeyHintEdit') : t('settings.models.apiKeyHintCreate')}
          >
            <Input
              type="password"
              placeholder={t('settings.models.apiKey')}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              autoComplete="new-password"
            />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={busy}>
            {t('settings.dialog.cancel')}
          </Button>
          <Button onClick={submit} disabled={busy}>
            {busy ? t('settings.dialog.saving') : t('settings.dialog.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function AgentsTab() {
  const t = useT()
  const agents = useAgents(false)
  const models = useApiModels()
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState<AgentProfile | null>(null)
  const [creating, setCreating] = useState(false)

  // UI 只管理 API Agent（pydantic_ai）；Codex / Web 路线不在前端做创建与编辑。
  const rows = (agents.data ?? []).filter((agent) => (agent.adapter_type ?? 'pydantic_ai') === 'pydantic_ai')
  const modelOptions = models.data ?? []
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: qk.agents(false) })
  }

  const toggleArchive = async (agent: AgentProfile) => {
    if (agent.archived) await api.unarchiveAgent(agent.id)
    else await api.archiveAgent(agent.id)
    refresh()
  }

  const remove = async (agent: AgentProfile) => {
    await api.deleteAgent(agent.id)
    refresh()
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <p className="text-xs text-fg-subtle">
          {t('settings.agents.count', { count: rows.length })}
        </p>
        <Button size="sm" onClick={() => setCreating(true)}>
          <Plus /> {t('settings.agents.add')}
        </Button>
      </div>
      {rows.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-fg-subtle">
          {t('settings.agents.empty')}
        </p>
      ) : (
        rows.map((agent) => (
          <div
            key={agent.id}
            className="flex items-center gap-3 rounded-lg border border-border bg-surface-1 px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-xs font-medium text-fg">{agent.name}</span>
                {agent.execution_mode === 'chat_reviewer' ? (
                  <Badge variant="neutral">
                    {agent.reviewer_slot === 'reviewer_b'
                      ? t('settings.reviewerSlot.reviewerB')
                      : t('settings.reviewerSlot.reviewerA')}
                  </Badge>
                ) : (
                  <Badge variant="outline">{t('settings.agentMode.agent')}</Badge>
                )}
                {agent.archived ? (
                  <Badge variant="neutral">{t('settings.agents.archived')}</Badge>
                ) : null}
              </div>
              <p className="truncate text-[10px] text-fg-subtle">
                {agent.role ?? '—'} · {modelOptions.find((m) => m.id === agent.model_config_id)?.display_name ?? agent.model_config_id ?? '—'}
              </p>
            </div>
            <Button size="sm" variant="ghost" onClick={() => setEditing(agent)} aria-label={t('settings.agents.editTitle')}>
              <PencilLine size={13} />
            </Button>
            <Button size="sm" variant="ghost" onClick={() => void toggleArchive(agent)}>
              <Archive size={13} />
            </Button>
            <Button size="sm" variant="danger-ghost" onClick={() => void remove(agent)} aria-label={t('settings.delete')}>
              <Trash2 size={13} />
            </Button>
          </div>
        ))
      )}

      <AgentDialog
        key={`${creating ? 'open' : 'closed'}-new`}
        open={creating}
        agent={null}
        modelOptions={modelOptions}
        onOpenChange={(open) => {
          setCreating(open)
        }}
        onSaved={() => {
          setCreating(false)
          refresh()
        }}
      />
      <AgentDialog
        key={editing ? `open-${editing.id}` : 'closed'}
        open={editing !== null}
        agent={editing}
        modelOptions={modelOptions}
        onOpenChange={(open) => {
          setEditing(open ? editing : null)
        }}
        onSaved={() => {
          setEditing(null)
          refresh()
        }}
      />
    </div>
  )
}

function AgentDialog({
  open,
  agent,
  modelOptions,
  onOpenChange,
  onSaved,
}: {
  open: boolean
  agent: AgentProfile | null
  onOpenChange: (open: boolean) => void
  modelOptions: ModelConfig[]
  onSaved: () => void
}) {
  const t = useT()
  const isEdit = agent !== null
  const [name, setName] = useState(agent?.name ?? '')
  const [modelConfigId, setModelConfigId] = useState(agent?.model_config_id ?? '')
  const [role, setRole] = useState(agent?.role || 'worker')
  const [executionMode, setExecutionMode] = useState<'agent' | 'chat_reviewer'>(
    agent?.execution_mode === 'chat_reviewer' ? 'chat_reviewer' : 'agent',
  )
  const [reviewerSlot, setReviewerSlot] = useState<'' | 'reviewer_a' | 'reviewer_b'>(
    agent?.reviewer_slot === 'reviewer_a' || agent?.reviewer_slot === 'reviewer_b'
      ? agent.reviewer_slot
      : '',
  )
  const [description, setDescription] = useState(agent?.description ?? '')
  const [systemPrompt, setSystemPrompt] = useState(agent?.system_prompt ?? '')
  const [defaultWorkspace, setDefaultWorkspace] = useState(agent?.default_workspace ?? '')
  const [permissions, setPermissions] = useState<Record<string, boolean>>({
    ...DEFAULT_AGENT_PERMISSIONS,
    ...(agent?.permissions ?? {}),
  })
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const roleOptions = AGENT_ROLE_PRESETS.some((item) => item.value === role)
    ? AGENT_ROLE_PRESETS
    : [...AGENT_ROLE_PRESETS, { value: role, labelKey: null as string | null }]
  const isChatReviewer = executionMode === 'chat_reviewer'

  const onModeChange = (value: 'agent' | 'chat_reviewer') => {
    setExecutionMode(value)
    if (value === 'agent') {
      setReviewerSlot('')
    } else if (!reviewerSlot) {
      setReviewerSlot('reviewer_a')
    }
  }

  const onSlotChange = (value: string) => {
    if (value === 'reviewer_a' || value === 'reviewer_b') {
      setReviewerSlot(value)
    } else {
      setReviewerSlot('')
    }
  }

  const submit = async () => {
    if (!name.trim()) {
      setError(t('settings.agents.required'))
      return
    }
    if (isChatReviewer && !reviewerSlot) {
      setError(t('settings.agents.reviewerSlotRequired'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const body: Record<string, unknown> = {
        name: name.trim(),
        model_config_id: modelConfigId || undefined,
        role: role.trim() || 'worker',
        execution_mode: executionMode,
        reviewer_slot: isChatReviewer ? reviewerSlot : '',
        description: description.trim() || undefined,
        system_prompt: systemPrompt.trim() || undefined,
        ...(isChatReviewer
          ? {}
          : {
              default_workspace: defaultWorkspace.trim() || undefined,
              permissions,
            }),
      }
      if (isEdit && agent) await api.updateAgent(agent.id, body)
      else await api.createAgent({ ...body, adapter_type: 'pydantic_ai' })
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(560px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>
            {isEdit ? t('settings.agents.editTitle') : t('settings.agents.addTitle')}
          </DialogTitle>
        </DialogHeader>
        {error ? (
          <p className="mx-5 mt-2 rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-xs text-danger">
            {error}
          </p>
        ) : null}
        <DialogBody className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t('settings.agents.name')}>
              <Input value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label={t('settings.agents.role')}>
              <Select value={role} onValueChange={setRole}>
                <SelectTrigger>
                  <SelectValue placeholder={t('settings.agents.rolePlaceholder')} />
                </SelectTrigger>
                <SelectContent>
                  {roleOptions.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.labelKey ? t(option.labelKey) : `${option.value}（${t('settings.agents.roleCustom')}）`}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t('settings.agents.executionMode')}>
              <Select value={executionMode} onValueChange={onModeChange}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {AGENT_MODE_PRESETS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {t(option.labelKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            {isChatReviewer ? (
              <Field label={t('settings.agents.reviewerSlot')}>
                <Select value={reviewerSlot} onValueChange={onSlotChange}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {REVIEWER_SLOT_PRESETS.filter((option) => option.value !== '').map((option) => (
                      <SelectItem key={option.value} value={option.value}>
                        {t(option.labelKey)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            ) : (
              <Field label={t('settings.agents.adapter')} hint={t('settings.agents.adapterHint')}>
                <Badge variant="outline">{t('settings.agents.adapterApi')}</Badge>
              </Field>
            )}
          </div>
          <Field label={t('settings.agents.model')}>
            <Select value={modelConfigId || undefined} onValueChange={setModelConfigId}>
              <SelectTrigger>
                <SelectValue placeholder={t('settings.agents.modelPlaceholder')} />
              </SelectTrigger>
              <SelectContent>
                {modelOptions.map((model) => (
                  <SelectItem key={model.id} value={model.id}>
                    {model.display_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t('settings.agents.description')}>
            <Input value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
          <Field label={t('settings.agents.systemPrompt')} hint={t('settings.agents.systemPromptHint')}>
            <Textarea
              rows={4}
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
            />
          </Field>
          {isChatReviewer ? (
            <Field hint={t('settings.agents.chatReviewerReadOnlyHint')}>
              <p className="text-[11px] text-fg-subtle">
                {t('settings.agents.chatReviewerReadOnlyHint')}
              </p>
            </Field>
          ) : (
            <Field label={t('settings.agents.defaultWorkspace')}>
              <Input value={defaultWorkspace} onChange={(e) => setDefaultWorkspace(e.target.value)} />
            </Field>
          )}
          <Field label={t('settings.agents.permissions')}>
            <div className="grid grid-cols-2 gap-2">
              {AGENT_PERMISSION_KEYS.map((key) => (
                <label
                  key={key}
                  className="flex items-center justify-between gap-2 rounded-md border border-border bg-surface-1 px-2.5 py-1.5 text-[11px] text-fg-muted"
                >
                  <span>{t(`settings.agents.permission.${key}`)}</span>
                  <Switch
                    checked={Boolean(permissions[key])}
                    disabled={isChatReviewer}
                    onCheckedChange={(checked) =>
                      setPermissions((prev) => ({ ...prev, [key]: checked }))
                    }
                  />
                </label>
              ))}
            </div>
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={busy}>
            {t('settings.dialog.cancel')}
          </Button>
          <Button onClick={submit} disabled={busy}>
            {busy ? t('settings.dialog.saving') : t('settings.dialog.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function AccountsTab() {
  const t = useT()
  const webAccounts = useWebAccounts()
  const codex = useCodexAccounts()
  const queryClient = useQueryClient()

  const webRows = (webAccounts.data ?? []) as Array<Record<string, unknown>>
  const codexData = codex.data ?? {}
  const codexItems = ((codexData.items as Array<Record<string, unknown>> | undefined) ?? [])
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: qk.webAccounts })
    void queryClient.invalidateQueries({ queryKey: qk.codexAccounts })
  }

  const removeWeb = async (id: string) => {
    await api.deleteWebAccount(id)
    refresh()
  }

  const codexLogin = async () => {
    const result = await api.codexLogin()
    if (result.ok) {
      // Device-code login needs polling; surface the id and let the user wait.
      window.setTimeout(refresh, 3000)
    }
    return result
  }

  return (
    <div className="flex flex-col gap-4">
      <section className="flex flex-col gap-2">
        <h2 className="text-xs font-semibold text-fg">{t('settings.accounts.webTitle')}</h2>
        {webRows.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.accounts.webEmpty')}</p>
        ) : (
          webRows.map((account) => (
            <div
              key={String(account.id)}
              className="flex items-center gap-3 rounded-lg border border-border bg-surface-1 px-3 py-2"
            >
              <div className="min-w-0 flex-1">
                <span className="block truncate text-xs font-medium text-fg">
                  {String(account.name ?? account.email ?? account.id)}
                </span>
                <span className="block truncate text-[10px] text-fg-subtle">
                  {String(account.id)} · {String(account.status ?? '—')}
                </span>
              </div>
              <Button size="sm" variant="danger-ghost" onClick={() => void removeWeb(String(account.id))}>
                <Trash2 size={13} />
              </Button>
            </div>
          ))
        )}
      </section>

      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold text-fg">{t('settings.accounts.codexTitle')}</h2>
          <Button size="sm" variant="secondary" onClick={() => void codexLogin()}>
            <Upload size={13} /> {t('settings.accounts.codexLogin')}
          </Button>
        </div>
        {codexData.ok === false ? (
          <p className="text-[11px] text-danger">{String(codexData.error ?? t('settings.accounts.codexUnavailable'))}</p>
        ) : codexItems.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.accounts.codexEmpty')}</p>
        ) : (
          codexItems.map((account) => (
            <div key={String(account.id ?? account.home_mode)} className="rounded-lg border border-border bg-surface-1 px-3 py-2">
              <span className="text-xs font-medium text-fg">
                {String(account.display_name ?? account.home_mode ?? account.id ?? '—')}
              </span>
              <span className="ml-2 text-[10px] text-fg-subtle">
                {String(account.logged_in ?? '—')}
              </span>
            </div>
          ))
        )}
      </section>
    </div>
  )
}

function RuntimeTab() {
  const t = useT()
  const queryClient = useQueryClient()
  const settings = useSettings()
  const guard = useGuardSettings()
  const guardEvents = useGuardEvents()
  const tools = useHarnessTools()
  const [guardDraft, setGuardDraft] = useState<Record<string, unknown> | null>(null)
  const [guardBusy, setGuardBusy] = useState(false)
  const [guardError, setGuardError] = useState<string | null>(null)

  const runtimeEntries = useMemo(() => {
    const data = settings.data as Record<string, unknown> | null | undefined
    return data ? Object.entries(data) : []
  }, [settings.data])
  const guardEntries = useMemo(() => {
    const data = guard.data as Record<string, unknown> | null | undefined
    return data ? Object.entries(data).filter(([key]) => key !== 'items') : []
  }, [guard.data])
  const guardData = (guard.data as Record<string, unknown> | null | undefined) ?? {}
  const guardEffective = guardDraft ?? guardData
  const thresholdValue = parseGuardPositiveInt(
    guardEffective.repeat_tool_threshold ?? 3,
    GUARD_INT_LIMITS.repeat_tool_threshold,
  )
  const windowValue = parseGuardPositiveInt(
    guardEffective.repeat_window ?? 12,
    GUARD_INT_LIMITS.repeat_window,
  )
  const guardValuesValid = thresholdValue !== null && windowValue !== null
  const saveGuard = async () => {
    if (!guardValuesValid) {
      setGuardError(t('settings.runtime.guardInvalid'))
      return
    }
    setGuardBusy(true)
    setGuardError(null)
    try {
      await api.updateGuardSettings({
        enabled: Boolean(guardEffective.enabled),
        checkpoints_enabled: Boolean(guardEffective.checkpoints_enabled),
        repeat_tool_threshold: thresholdValue,
        repeat_window: windowValue,
      })
      setGuardDraft(null)
      await queryClient.invalidateQueries({ queryKey: qk.guardSettings })
    } catch (err) {
      setGuardError(err instanceof Error ? err.message : String(err))
    } finally {
      setGuardBusy(false)
    }
  }
  const events = guardEvents.data ?? []
  const toolRows = useMemo(() => {
    const data = tools.data as Record<string, unknown> | null | undefined
    const items = data?.items as Array<Record<string, unknown>> | undefined
    return items ?? []
  }, [tools.data])

  return (
    <div className="flex flex-col gap-4">
      <section className="flex flex-col gap-1.5">
        <h2 className="text-xs font-semibold text-fg">{t('settings.runtime.title')}</h2>
        {runtimeEntries.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.runtime.empty')}</p>
        ) : (
          runtimeEntries.map(([key, value]) => (
            <div key={key} className="flex items-start gap-2 text-[11px]">
              <span className="w-44 shrink-0 text-fg-subtle">{runtimeKeyLabel(key)}</span>
              <span className="min-w-0 break-all text-fg">{formatJson(value)}</span>
            </div>
          ))
        )}
      </section>

      <section className="flex flex-col gap-1.5">
        <h2 className="text-xs font-semibold text-fg">{t('settings.runtime.guardTitle')}</h2>
        {guardError ? <p className="text-[11px] text-danger">{guardError}</p> : null}
        {guardEntries.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.runtime.guardEmpty')}</p>
        ) : (
          <>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="flex items-center justify-between gap-2 rounded-md border border-border bg-surface-1 px-2.5 py-1.5 text-[11px] text-fg-muted">
                <span>{t('settings.runtime.guardEnabled')}</span>
                <Switch
                  checked={Boolean(guardEffective.enabled)}
                  onCheckedChange={(checked) => setGuardDraft({ ...guardEffective, enabled: checked })}
                />
              </label>
              <label className="flex items-center justify-between gap-2 rounded-md border border-border bg-surface-1 px-2.5 py-1.5 text-[11px] text-fg-muted">
                <span>{t('settings.runtime.guardCheckpoints')}</span>
                <Switch
                  checked={Boolean(guardEffective.checkpoints_enabled)}
                  onCheckedChange={(checked) =>
                    setGuardDraft({ ...guardEffective, checkpoints_enabled: checked })
                  }
                />
              </label>
              <Field label={t('settings.runtime.guardRepeatThreshold')}>
                <Input
                  type="number"
                  min={GUARD_INT_LIMITS.repeat_tool_threshold.min}
                  max={GUARD_INT_LIMITS.repeat_tool_threshold.max}
                  value={String(guardEffective.repeat_tool_threshold ?? 3)}
                  onChange={(e) =>
                    setGuardDraft({ ...guardEffective, repeat_tool_threshold: e.target.value })
                  }
                />
              </Field>
              <Field label={t('settings.runtime.guardRepeatWindow')}>
                <Input
                  type="number"
                  min={GUARD_INT_LIMITS.repeat_window.min}
                  max={GUARD_INT_LIMITS.repeat_window.max}
                  value={String(guardEffective.repeat_window ?? 12)}
                  onChange={(e) =>
                    setGuardDraft({ ...guardEffective, repeat_window: e.target.value })
                  }
                />
              </Field>
            </div>
            <div className="flex justify-end">
              <Button size="sm" disabled={guardDraft === null || guardBusy || !guardValuesValid} onClick={() => void saveGuard()}>
                {guardBusy ? t('settings.dialog.saving') : t('settings.dialog.save')}
              </Button>
            </div>
          </>
        )}
      </section>

      <section className="flex flex-col gap-1.5">
        <h2 className="text-xs font-semibold text-fg">{t('settings.runtime.eventsTitle')}</h2>
        {events.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.runtime.eventsEmpty')}</p>
        ) : (
          events.slice(0, 12).map((event, index) => (
            <p key={index} className="truncate text-[10px] text-fg-subtle">
              {String(event.created_at ?? '')} · {String(event.kind ?? event.action ?? '')} ·{' '}
              {String(event.message ?? event.detail ?? '')}
            </p>
          ))
        )}
      </section>

      <section className="flex flex-col gap-1.5">
        <h2 className="text-xs font-semibold text-fg">{t('settings.runtime.toolsTitle')}</h2>
        {toolRows.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.runtime.toolsEmpty')}</p>
        ) : (
          toolRows.map((tool) => (
            <div key={String(tool.name)} className="flex items-center gap-2 text-[11px]">
              <Badge variant="neutral" className="px-1.5 py-0 text-[10px]">
                {String(tool.name ?? '?')}
              </Badge>
              <span className="truncate text-fg-subtle">
                {String(tool.description ?? tool.summary ?? '')}
              </span>
            </div>
          ))
        )}
      </section>
    </div>
  )
}

function ProbeDialog({
  model,
  result,
  onClose,
  onConfirm,
}: {
  model: ModelConfig | null
  result: string | null
  onClose: () => void
  onConfirm: (apiKey: string) => void
}) {
  const t = useT()
  const [apiKey, setApiKey] = useState('')
  if (!model) return null
  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="w-[min(460px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>
            {t('settings.models.probe')} ﾷ {model.display_name}
          </DialogTitle>
          <DialogDescription>{t('settings.models.probeDesc')}</DialogDescription>
        </DialogHeader>
        {result ? (
          <p className="mx-5 mt-2 rounded-md border border-border bg-surface-2 px-2.5 py-1.5 text-[11px] text-fg-muted">
            {result}
          </p>
        ) : null}
        <DialogBody className="grid gap-3 px-5">
          <Field label={t('settings.models.apiKey')} hint={t('settings.models.probeKeyHint')}>
            <Input
              type="password"
              placeholder={t('settings.models.apiKey')}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              autoComplete="new-password"
            />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            {t('settings.dialog.cancel')}
          </Button>
          <Button onClick={() => onConfirm(apiKey)}>{t('settings.dialog.confirm')}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
