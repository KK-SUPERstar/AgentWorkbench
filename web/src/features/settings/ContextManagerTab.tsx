import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk, useContextManagerSettings, useModels } from '../../api/queries'
import type { ContextManagerSettings } from '../../api/types'
import { useT } from '../../lib/i18n'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { Field, Input } from '../../components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui/select'
import { numericField, percentToFraction } from './context-manager-utils'

function pct(value: number): string {
  return String(Math.round(value * 1000) / 10)
}

export function ContextManagerTab() {
  const t = useT()
  const queryClient = useQueryClient()
  const settings = useContextManagerSettings()
  const models = useModels(false)
  const data = settings.data

  const [enabled, setEnabled] = useState(true)
  const [executor, setExecutor] = useState<'builtin' | 'external'>('builtin')
  const [pre, setPre] = useState('40')
  const [snapshot, setSnapshot] = useState('60')
  const [compact, setCompact] = useState('75')
  const [force, setForce] = useState('90')
  const [keepMessages, setKeepMessages] = useState('12')
  const [pinnedTokens, setPinnedTokens] = useState('1000')
  const [baseUrl, setBaseUrl] = useState('')
  const [externalModel, setExternalModel] = useState('')
  const [apiKeyEnv, setApiKeyEnv] = useState('AGENT_WORKBENCH_COMPACTION_API_KEY')
  const [timeoutS, setTimeoutS] = useState('30')
  const [cooldown, setCooldown] = useState('300')
  const [blockCooldown, setBlockCooldown] = useState('60')
  const [autoPaused, setAutoPaused] = useState(false)
  const [maxChars, setMaxChars] = useState('48000')
  const [selectedModelId, setSelectedModelId] = useState('')
  const [externalAck, setExternalAck] = useState(false)
  const [includeToolResults, setIncludeToolResults] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!data) return
    applySettings(data)
  }, [data])

  const applySettings = (s: ContextManagerSettings) => {
    setEnabled(Boolean(s.enabled))
    setExecutor(s.executor === 'external' ? 'external' : 'builtin')
    setPre(pct(s.pre_fraction))
    setSnapshot(pct(s.snapshot_fraction))
    setCompact(pct(s.compact_fraction))
    setForce(pct(s.force_fraction))
    setKeepMessages(String(s.keep_messages))
    setPinnedTokens(String(s.pinned_max_tokens))
    setBaseUrl(s.external_base_url ?? '')
    setExternalModel(s.external_model ?? '')
    setApiKeyEnv(s.external_api_key_env ?? 'AGENT_WORKBENCH_COMPACTION_API_KEY')
    setTimeoutS(String(s.external_timeout_s ?? 30))
    setCooldown(String(s.cooldown_seconds ?? 300))
    setBlockCooldown(String(s.block_cooldown_seconds ?? 60))
    setAutoPaused(Boolean(s.auto_compaction_paused))
    setMaxChars(String(s.max_transcript_chars ?? 48000))
    setExternalAck(Boolean(s.external_ack_full_history))
    setIncludeToolResults(Boolean(s.external_include_tool_results))
    setSelectedModelId('')
  }

  const refreshMetrics = async () => {
    await api.contextManagerSettings()
    await settings.refetch()
  }

  const modelRows = models.data ?? []
  const chooseConfiguredModel = (modelId: string) => {
    setSelectedModelId(modelId)
    const found = modelRows.find((item) => item.id === modelId)
    if (!found) return
    setExecutor('external')
    setBaseUrl(found.base_url || '')
    setExternalModel(found.model_id || '')
  }

  const save = async () => {
    setBusy(true)
    setError(null)
    setMessage(null)
    const parsePercent = (raw: string, name: string) => {
      try {
        return percentToFraction(raw, name)
      } catch {
        throw new Error(t('settings.context.invalidNumber', { field: name }))
      }
    }
    try {
      const payload: Partial<ContextManagerSettings> = {
        enabled,
        executor,
        pre_fraction: parsePercent(pre, 'pre_fraction'),
        snapshot_fraction: parsePercent(snapshot, 'snapshot_fraction'),
        compact_fraction: parsePercent(compact, 'compact_fraction'),
        force_fraction: parsePercent(force, 'force_fraction'),
        keep_messages: numericField(keepMessages, 'keep_messages', true),
        pinned_max_tokens: numericField(pinnedTokens, 'pinned_max_tokens', true),
        external_base_url: baseUrl.trim(),
        external_model: externalModel.trim(),
        external_api_key_env: apiKeyEnv.trim(),
        external_timeout_s: numericField(timeoutS, 'external_timeout_s'),
        cooldown_seconds: numericField(cooldown, 'cooldown_seconds', true),
        block_cooldown_seconds: numericField(blockCooldown, 'block_cooldown_seconds', true),
        auto_compaction_paused: autoPaused,
        max_transcript_chars: numericField(maxChars, 'max_transcript_chars', true),
        external_ack_full_history: externalAck,
        external_include_tool_results: includeToolResults,
      }
      const updated = await api.updateContextManagerSettings(payload)
      applySettings(updated)
      setMessage(t('settings.context.saved'))
      await queryClient.invalidateQueries({ queryKey: qk.contextManagerSettings })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const metrics = data?.metrics
  const lastAudit = metrics?.last_audit
  const auditRows = useMemo(() => {
    if (!lastAudit) return []
    return [
      ['executor', lastAudit.executor],
      ['tokens_before / after', `${lastAudit.tokens_before} → ${lastAudit.tokens_after} (saved ${lastAudit.saved_tokens})`],
      ['source_watermark', String(lastAudit.source_watermark)],
      ['switch_point', lastAudit.switch_point],
      ['stable_only / incremental', `${String(lastAudit.stable_only)} / ${String(lastAudit.incremental)}`],
      ['warnings', (lastAudit.warnings ?? []).join(', ') || 'none'],
      ['recorded_at', lastAudit.recorded_at],
    ]
  }, [lastAudit])

  return (
    <div className="flex flex-col gap-4 overflow-auto pb-6" data-testid="context-manager-tab">
      <section className="flex flex-col gap-2 rounded-lg border border-border bg-surface-1 p-3">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-semibold text-fg">{t('settings.context.title')}</h2>
            <p className="mt-1 text-[11px] text-fg-subtle">{t('settings.context.desc')}</p>
          </div>
          <Badge variant={enabled ? 'success' : 'neutral'}>
            {enabled ? t('settings.context.enabled') : t('settings.context.disabled')}
          </Badge>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => setEnabled(event.target.checked)}
              data-testid="context-enabled"
            />
            {t('settings.context.enabledLabel')}
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={autoPaused}
              onChange={(event) => setAutoPaused(event.target.checked)}
              data-testid="context-auto-paused"
            />
            {t('settings.context.pauseAuto')}
          </label>
          <div className="flex items-center gap-2">
            <span className="text-fg-subtle">{t('settings.context.executor')}</span>
            <Select value={executor} onValueChange={(value) => setExecutor(value as 'builtin' | 'external')}>
              <SelectTrigger className="h-7 w-40" data-testid="context-executor">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="builtin">{t('settings.context.executorBuiltin')}</SelectItem>
                <SelectItem value="external">{t('settings.context.executorExternal')}</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
        {autoPaused ? (
          <p className="text-[11px] text-warning" data-testid="context-paused-warning">
            {t('settings.context.pauseOverflowWarning')}
          </p>
        ) : null}
        <p className="text-[11px] text-fg-subtle">{t('settings.context.autoPauseHint')}</p>
        <p className="text-[11px] text-fg-subtle">{t('settings.context.safeNote')}</p>
      </section>

      <section className="grid grid-cols-2 gap-3 rounded-lg border border-border bg-surface-1 p-3 md:grid-cols-4">
        <Field label={t('settings.context.prePercent')} hint="≥40% 异步预压缩">
          <Input value={pre} onChange={(e) => setPre(e.target.value)} inputMode="decimal" />
        </Field>
        <Field label={t('settings.context.snapshotPercent')} hint="≥60% 快照就绪">
          <Input value={snapshot} onChange={(e) => setSnapshot(e.target.value)} inputMode="decimal" />
        </Field>
        <Field label={t('settings.context.compactPercent')} hint="≥75% 请求前同步压缩">
          <Input value={compact} onChange={(e) => setCompact(e.target.value)} inputMode="decimal" />
        </Field>
        <Field label={t('settings.context.forcePercent')} hint="≥90% turn 边界强制保护">
          <Input value={force} onChange={(e) => setForce(e.target.value)} inputMode="decimal" />
        </Field>
        <Field label={t('settings.context.keepMessages')} hint="保留尾部消息数（含当前 ask）">
          <Input value={keepMessages} onChange={(e) => setKeepMessages(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label={t('settings.context.pinnedTokens')} hint="pinned facts token 预算">
          <Input value={pinnedTokens} onChange={(e) => setPinnedTokens(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label={t('settings.context.cooldown')} hint="external 失败冷却秒数">
          <Input value={cooldown} onChange={(e) => setCooldown(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label={t('settings.context.blockCooldown')} hint={t('settings.context.blockCooldownHint')}>
          <Input value={blockCooldown} onChange={(e) => setBlockCooldown(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label={t('settings.context.maxChars')} hint="原文重建字符上限">
          <Input value={maxChars} onChange={(e) => setMaxChars(e.target.value)} inputMode="numeric" />
        </Field>
      </section>

      <section className="flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-3">
        <h2 className="text-xs font-semibold text-fg">{t('settings.context.externalTitle')}</h2>
        <p className="text-[11px] text-fg-subtle">{t('settings.context.externalNote')}</p>
        <Field label={t('settings.context.quickModel')} hint={t('settings.context.quickModelHint')}>
          <Select value={selectedModelId} onValueChange={chooseConfiguredModel}>
            <SelectTrigger className="h-7 w-full" data-testid="context-model-select">
              <SelectValue placeholder={t('settings.context.quickModelPlaceholder')} />
            </SelectTrigger>
            <SelectContent>
              {modelRows.map((model) => (
                <SelectItem key={model.id} value={model.id}>
                  {model.display_name} · {model.model_id}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <div className="grid gap-3 md:grid-cols-2">
          <Field label={t('settings.context.baseUrl')}>
            <Input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.example.com/v1" />
          </Field>
          <Field label={t('settings.context.modelId')}>
            <Input value={externalModel} onChange={(e) => setExternalModel(e.target.value)} placeholder="cheap-summarizer" />
          </Field>
          <Field label={t('settings.context.apiKeyEnv')} hint={t('settings.context.apiKeyEnvHint')}>
            <Input value={apiKeyEnv} onChange={(e) => setApiKeyEnv(e.target.value)} />
          </Field>
          <Field label={t('settings.context.timeoutS')}>
            <Input value={timeoutS} onChange={(e) => setTimeoutS(e.target.value)} inputMode="decimal" />
          </Field>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-fg-subtle">
          <Badge variant={data?.external_api_key_configured ? 'success' : 'neutral'}>
            {data?.external_api_key_configured
              ? t('settings.context.keyConfigured')
              : t('settings.context.keyNotConfigured')}
          </Badge>
          <span>{t('settings.context.keyStoredInEnv')}</span>
        </div>
        <div className="flex flex-col gap-2 rounded border border-amber-500/30 bg-amber-500/5 p-2 text-[11px]">
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              checked={externalAck}
              onChange={(event) => setExternalAck(event.target.checked)}
              data-testid="context-external-ack"
            />
            <span>{t('settings.context.externalAck')}</span>
          </label>
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              checked={includeToolResults}
              disabled={!externalAck}
              onChange={(event) => setIncludeToolResults(event.target.checked)}
              data-testid="context-external-include-tools"
            />
            <span>{t('settings.context.externalIncludeTools')}</span>
          </label>
          <span className="text-fg-subtle">{t('settings.context.externalPrivacyHint')}</span>
        </div>
      </section>

      <div className="flex items-center gap-3">
        <Button size="sm" onClick={() => void save()} disabled={busy} data-testid="context-save">
          {busy ? t('settings.context.saving') : t('settings.context.save')}
        </Button>
        {message ? <span className="text-[11px] text-emerald-600">{message}</span> : null}
        {error ? <span className="text-[11px] text-red-600">{error}</span> : null}
      </div>

      <section className="flex flex-col gap-2 rounded-lg border border-border bg-surface-1 p-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold text-fg">{t('settings.context.metricsTitle')}</h2>
          <Button size="sm" variant="ghost" onClick={() => void refreshMetrics()}>
            {t('settings.context.refresh')}
          </Button>
        </div>
        {!metrics ? (
          <p className="text-[11px] text-fg-subtle">{t('settings.context.metricsEmpty')}</p>
        ) : (
          <div className="grid gap-2 text-[11px] md:grid-cols-2">
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">runs_total</span><span>{metrics.runs_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">tokens_before / after</span><span>{metrics.tokens_before_total ?? 0} / {metrics.tokens_after_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">fallback_total</span><span>{metrics.fallback_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">external_failures_total</span><span>{metrics.external_failures_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">background completed / applied</span><span>{metrics.background_completed_total ?? 0} / {metrics.background_applied_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">turn boundary forced</span><span>{metrics.turn_boundary_forced_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">force blocked</span><span>{metrics.force_blocked_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">cooldown skipped / blocked</span><span>{metrics.force_cooldown_skipped_total ?? 0} / {metrics.force_cooldown_blocked_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">cooldown reset / paused</span><span>{metrics.force_cooldown_reset_total ?? 0} / {metrics.auto_compaction_paused_total ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">switch p50 / p95 (ms)</span><span>{metrics.switch_latency_ms?.p50 ?? 0} / {metrics.switch_latency_ms?.p95 ?? 0}</span></div>
            <div className="flex justify-between gap-2"><span className="text-fg-subtle">last_fraction</span><span>{((metrics.last_fraction_permille ?? 0) / 10).toFixed(1)}%</span></div>
          </div>
        )}
        {lastAudit ? (
          <div className="mt-2 flex flex-col gap-1 border-t border-border pt-2 text-[11px]">
            <h3 className="font-medium text-fg">{t('settings.context.lastAudit')}</h3>
            {auditRows.map(([key, value]) => (
              <div key={key} className="flex gap-2">
                <span className="w-44 shrink-0 text-fg-subtle">{key}</span>
                <span className="min-w-0 break-all text-fg">{value}</span>
              </div>
            ))}
          </div>
        ) : null}
      </section>
    </div>
  )
}