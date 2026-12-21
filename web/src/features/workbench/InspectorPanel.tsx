import { Activity, BrainCircuit, Cpu, Gauge, Info, Radio, ShieldCheck, Wrench } from 'lucide-react'
import type { ReactNode } from 'react'
import { useSessionContext, useSessionMetrics, useSessionSignals } from '../../api/queries'
import type { Json, LiveTurn } from '../../api/types'
import { useT } from '../../lib/i18n'
import { formatNumber, formatTime, shortId } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { EmptyState } from '../../components/ui/empty-state'
import { ResizeHandle } from '../../components/ui/resize-handle'
import { Tooltip } from '../../components/ui/tooltip'
import { SectionTitle } from '../../components/ui/page'
import { Skeleton } from '../../components/ui/spinner'
import { SessionSubscriptionsPanel } from './SessionSubscriptionsPanel'
import { formatSignalAge } from './subscription-utils'

const EMPTY_ADVICE: Json[] = []

export function InspectorPanel({ sessionId, live }: { sessionId: string; live?: LiveTurn }) {
  const t = useT()
  const context = useSessionContext(sessionId)
  const metrics = useSessionMetrics(sessionId)
  const signals = useSessionSignals(sessionId)
  const indexState = useAppStore((state) => state.indexStates[sessionId])
  const advice = useAppStore((state) => state.readAdvice[sessionId]) ?? EMPTY_ADVICE
  const width = useAppStore((state) => state.prefs.inspectorWidth)
  const setPref = useAppStore((state) => state.setPref)
  const openDialog = useAppStore((state) => state.openDialog)

  const usage = (metrics.data?.usage ?? {}) as Json
  const pending = context.data?.pending ?? 0
  const memory = context.data?.memory
  const task = context.data?.task
  const permissions = Object.values(context.data?.permissions ?? {}).filter(Boolean).length
  const subscriptions = context.data?.subscriptions?.length ?? 0
  const collaborations = context.data?.collaborations?.length ?? 0

  return (
    <aside
      className="relative flex h-full shrink-0 flex-col overflow-y-auto border-l border-border bg-surface-1"
      style={{ width }}
      aria-label={t('inspector.title')}
    >
      <ResizeHandle
        edge="left"
        label={t('layout.resizeInspector')}
        value={width}
        min={280}
        max={520}
        onChange={(next) => setPref('inspectorWidth', next)}
      />
      <div className="flex items-center justify-between border-b border-border px-4 py-3">
        <div className="flex items-center gap-1.5 text-[var(--font-size-sm)] font-semibold text-fg">
          <Gauge size={14} className="text-accent" />
          {t('inspector.title')}
        </div>
        <div className="flex items-center gap-1">
          <Tooltip content={t('session.info')}>
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label={t('session.info')}
              onClick={() => openDialog('session-info', { sessionId })}
            >
              <Info />
            </Button>
          </Tooltip>
          <Badge variant="outline">{shortId(sessionId)}</Badge>
        </div>
      </div>

      <div className="flex flex-col gap-4 p-4">
        <section className="flex flex-col gap-2">
          <SectionTitle hint="真实运行数据">{t('inspector.tab.overview')}</SectionTitle>
          {metrics.isLoading ? (
            <Skeleton className="h-20" />
          ) : (
            <div className="grid grid-cols-2 gap-2">
              <Metric label={t('inspector.metrics.turns')} value={formatNumber(metrics.data?.turn_count as number)} icon={<Activity size={11} />} />
              <Metric label="Steps" value={formatNumber(metrics.data?.step_count as number)} icon={<Cpu size={11} />} />
              <Metric
                label={t('inspector.metrics.tokens')}
                value={formatNumber((usage.total_tokens as number) ?? 0)}
                icon={<BrainCircuit size={11} />}
              />
              <Metric
                label={t('inspector.metrics.tools')}
                value={formatNumber((usage.tool_calls as number) ?? 0)}
                icon={<Wrench size={11} />}
              />
            </div>
          )}
          <div className="flex flex-col gap-1 rounded-lg border border-border bg-surface-2 p-2.5 text-[11px] text-fg-muted">
            <Row label={t('inspector.pending')} value={String(pending)} />
            <Row label={t('inspector.tab.memory')} value={memory?.enabled ? t('common.on') : t('common.off')} />
            <Row label={t('inspector.tab.permissions')} value={String(permissions)} />
            <Row label="Subscriptions" value={String(subscriptions)} />
            <Row label="Collaborations" value={String(collaborations)} />
            {task ? <Row label="Task" value={String(task.title ?? task.id)} /> : null}
          </div>
        </section>

        {/* F-06：SignalHub 协作成员信号（状态 / age / stale 告警） */}
        <section className="flex flex-col gap-2">
          <SectionTitle hint={`${signals.data?.length ?? 0}`}>
            {t('inspector.signals.title')}
          </SectionTitle>
          {signals.isLoading ? (
            <Skeleton className="h-12" />
          ) : !signals.data || signals.data.length === 0 ? (
            <EmptyState compact icon={<Radio />} title={t('inspector.signals.empty')} />
          ) : (
            <div className="flex flex-col gap-1.5">
              {signals.data.map((item, index) => {
                const name = String(item.name ?? item.session_id ?? '—')
                const status = String(item.status ?? 'idle')
                const stale = Boolean(item.stale)
                const age = formatSignalAge(item.last_event_age_s as number | null | undefined)
                return (
                  <div
                    key={`${String(item.collaboration_id ?? '')}:${String(item.session_id ?? index)}`}
                    className="rounded-lg border border-border bg-surface-2 px-2.5 py-2 text-[11px]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium text-fg">{name}</span>
                      <div className="flex items-center gap-1">
                        <Badge variant={status === 'failed' ? 'danger' : status === 'running' || status === 'tool' ? 'accent' : 'outline'}>
                          {status}
                        </Badge>
                        {stale ? <Badge variant="warning">{t('inspector.signals.stale')}</Badge> : null}
                      </div>
                    </div>
                    <div className="mt-1 flex items-center justify-between text-[10px] text-fg-subtle">
                      <span>
                        age {age} · pending {String(item.pending_deliveries ?? 0)}
                      </span>
                      <span className="truncate font-mono">
                        {String(item.turn_status ?? item.last_event_kind ?? '')}
                      </span>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>

        <SessionSubscriptionsPanel sessionId={sessionId} />

        {indexState ? (
          <section className="flex flex-col gap-2">
            <SectionTitle hint={String(indexState.phase ?? '')}>代码索引</SectionTitle>
            <div className="rounded-lg border border-border bg-surface-2 p-2.5 text-[11px] text-fg-muted">
              <Row label="Workspace" value={String(indexState.workspace ?? '—')} />
              <Row label="Files" value={formatNumber(indexState.files as number)} />
              <Row label="Symbols" value={formatNumber(indexState.symbols as number)} />
              <Row label="Parser" value={String(indexState.parser ?? '—')} />
            </div>
          </section>
        ) : null}

        <section className="flex flex-col gap-2">
          <SectionTitle hint={live?.running ? '流式' : undefined}>{t('chat.toolCalls')}</SectionTitle>
          {!live || live.tools.length === 0 ? (
            <EmptyState compact icon={<Wrench />} title={t('inspector.noTools')} />
          ) : (
            <div className="flex flex-col gap-1.5">
              {live.tools.map((tool) => (
                <div
                  key={tool.callId}
                  className="rounded-lg border border-border bg-surface-2 px-2.5 py-2 text-[11px]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium text-fg">{tool.name}</span>
                    <Badge
                      variant={
                        tool.status === 'completed'
                          ? 'success'
                          : tool.status === 'failed'
                            ? 'danger'
                            : tool.status === 'running'
                              ? 'accent'
                              : 'neutral'
                      }
                    >
                      {tool.status}
                    </Badge>
                  </div>
                  <div className="mt-1 flex items-center justify-between text-fg-subtle">
                    <span className="font-mono">{shortId(tool.callId, 10)}</span>
                    <span>{formatTime(new Date().toISOString())}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {advice.length > 0 ? (
          <section className="flex flex-col gap-2">
            <SectionTitle hint="重复/过期读取提示">读取建议</SectionTitle>
            <div className="flex flex-col gap-1.5">
              {advice.slice(-4).map((item, index) => (
                <div key={index} className="rounded-md border border-warning/30 bg-warning-dim px-2 py-1.5 text-[11px] text-fg-muted">
                  <div className="truncate font-mono text-fg">{String(item.path ?? '')}</div>
                  <div className="mt-0.5">
                    {String(item.repeat ? '重复读取' : '内容已变化')} · v{String(item.version ?? '?')}
                  </div>
                </div>
              ))}
            </div>
          </section>
        ) : null}

        <div className="flex items-start gap-1.5 rounded-md border border-border bg-surface-2 px-2.5 py-2 text-[10px] leading-relaxed text-fg-subtle">
          <ShieldCheck size={13} className="mt-0.5 shrink-0 text-success" />
          <span>执行在本地后端进行；关闭浏览器不会停止 Agent。</span>
        </div>
      </div>
    </aside>
  )
}

function Metric({ label, value, icon }: { label: string; value: string; icon: ReactNode }) {
  return (
    <div className="rounded-lg border border-border bg-surface-2 px-2.5 py-2">
      <div className="flex items-center gap-1 text-[10px] text-fg-subtle">
        {icon}
        {label}
      </div>
      <div className="mt-0.5 text-[var(--font-size-lg)] font-semibold tabular-nums text-fg">{value}</div>
    </div>
  )
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="truncate text-fg-subtle">{label}</span>
      <span className="max-w-[58%] truncate text-right text-fg-muted" title={value}>
        {value}
      </span>
    </div>
  )
}
