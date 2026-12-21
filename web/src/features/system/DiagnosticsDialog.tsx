import { Activity, Database, Gauge, RefreshCw, ScrollText, Server, Terminal, X } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import type { Json } from '../../api/types'
import {
  qk,
  useCrashLogs,
  useLogTail,
  useSystemInfo,
  useSystemStats,
  useTraceLogs,
} from '../../api/queries'
import { useT } from '../../lib/i18n'
import { cn, formatDuration, formatTime } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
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
import { EmptyState } from '../../components/ui/empty-state'
import { Input } from '../../components/ui/input'
import { SectionTitle } from '../../components/ui/page'
import { Skeleton } from '../../components/ui/spinner'

const LOG_CATEGORIES = ['process', 'comm', 'agent', 'tool', 'audit', 'crash', 'perf'] as const
type LogCategory = (typeof LOG_CATEGORIES)[number]

export function DiagnosticsDialog({
  open,
  onOpenChange,
  traceId,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  traceId?: string
}) {
  const t = useT()
  const connection = useAppStore((state) => state.connection)
  const backend = useAppStore((state) => state.backend)
  const info = useSystemInfo(open)
  const stats = useSystemStats(open)
  const runtime = useQuery({
    queryKey: qk.systemMetrics,
    queryFn: () => api.systemMetrics(),
    enabled: open,
    refetchInterval: open ? 5_000 : false,
  })
  const crashes = useCrashLogs(open)
  const [category, setCategory] = useState<LogCategory>('process')
  const logs = useLogTail(category, open)
  const [traceInput, setTraceInput] = useState(traceId ?? '')
  const [submittedTrace, setSubmittedTrace] = useState<string | null>(traceId ?? null)
  const trace = useTraceLogs(submittedTrace, open)

  const facts = (info.data ?? {}) as Json
  const counts = (stats.data ?? {}) as Json
  const rt = runtime.data
  const queues = rt?.queues
  const inference = rt?.inference_semaphore
  const deliveries = rt?.deliveries
  const watchdog = rt?.watchdog
  const rows = (logs.data ?? []).slice().reverse()
  const traceRows = (trace.data?.items ?? []).slice(0, 100)

  const submitTrace = (event: FormEvent) => {
    event.preventDefault()
    const next = traceInput.trim()
    setSubmittedTrace(next || null)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(880px,calc(100vw-40px))]">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <ScrollText size={17} className="text-accent" />
            {t('diagnostics.title')}
          </DialogTitle>
          <DialogDescription>{t('diagnostics.description')}</DialogDescription>
        </DialogHeader>

        <DialogBody className="flex flex-col gap-4">
          <section className="grid gap-2 sm:grid-cols-3">
            <Fact
              icon={<Server size={12} />}
              label={t('diagnostics.health')}
              value={
                backend.healthy
                  ? `${t('connection.connected')} · ${backend.latencyMs ?? '—'}ms`
                  : `${t('connection.backendDown')} · ${connection}`
              }
              tone={backend.healthy ? 'success' : 'danger'}
            />
            <Fact
              icon={<Gauge size={12} />}
              label={t('diagnostics.uptime')}
              value={formatDuration(facts.uptime_ms as number)}
            />
            <Fact
              icon={<Terminal size={12} />}
              label={t('diagnostics.pid')}
              value={String(facts.pid ?? '—')}
            />
            <Fact
              icon={<Activity size={12} />}
              label={t('diagnostics.wsClients')}
              value={`${counts.ws_clients ?? '—'} / backlog ${counts.ws_backlog ?? '—'} / dropped ${
                counts.ws_dropped ?? '—'
              }`}
            />
            <Fact
              icon={<Database size={12} />}
              label={t('diagnostics.dbVersion')}
              value={String(facts.db_version ?? '—')}
            />
            <Fact
              icon={<ScrollText size={12} />}
              label={t('diagnostics.sessions')}
              value={`${counts.sessions ?? '—'} sessions · ${counts.tasks ?? '—'} tasks`}
            />
            <Fact
              icon={<Activity size={12} />}
              label={t('diagnostics.queue')}
              value={
                rt?.available
                  ? `depth ${queues?.queue_depth ?? 0} · busy ${queues?.busy_workers ?? 0}/${
                      queues?.workers ?? 0
                    }`
                  : '—'
              }
            />
            <Fact
              icon={<Gauge size={12} />}
              label={t('diagnostics.semaphore')}
              value={
                inference
                  ? `${inference.in_use}/${inference.limit} in use · wait ${inference.waiting} · avg ${
                      inference.wait_ms?.avg ?? 0
                    }ms`
                  : '—'
              }
            />
            <Fact
              icon={<Database size={12} />}
              label={t('diagnostics.deliveries')}
              value={
                deliveries
                  ? `backlog ${deliveries.backlog ?? 0} (q${deliveries.queued ?? 0} / c${
                      deliveries.claimed ?? 0
                    } / r${deliveries.running ?? 0})`
                  : '—'
              }
            />
            <Fact
              icon={<RefreshCw size={12} />}
              label={t('diagnostics.watchdog')}
              value={
                watchdog
                  ? `compensated ${watchdog.compensated_sessions_total ?? 0} · scans ${
                      watchdog.scans_total ?? 0
                    }`
                  : '—'
              }
            />
          </section>

          <section className="flex flex-col gap-1 rounded-lg border border-border bg-surface-2 px-3 py-2 text-[11px] text-fg-muted">
            <div className="flex gap-2">
              <span className="w-20 shrink-0 text-fg-subtle">data</span>
              <span className="min-w-0 truncate font-mono" title={String(facts.data_dir ?? '')}>
                {String(facts.data_dir ?? '—')}
              </span>
            </div>
            <div className="flex gap-2">
              <span className="w-20 shrink-0 text-fg-subtle">logs</span>
              <span className="min-w-0 truncate font-mono" title={String(facts.log_dir ?? '')}>
                {String(facts.log_dir ?? '—')}
              </span>
            </div>
            <div className="flex gap-2">
              <span className="w-20 shrink-0 text-fg-subtle">version</span>
              <span className="font-mono">
                {String(facts.version ?? backend.version ?? '—')} · {String(facts.host ?? '')}:
                {String(facts.port ?? '')}
              </span>
            </div>
          </section>

          <section className="flex flex-col gap-2">
            <SectionTitle hint={`${traceRows.length}`}>{t('diagnostics.trace')}</SectionTitle>
            <form onSubmit={submitTrace} className="flex items-center gap-2">
              <Input
                value={traceInput}
                onChange={(event) => setTraceInput(event.target.value)}
                placeholder={t('diagnostics.tracePlaceholder')}
                className="h-8 font-mono text-[12px]"
                spellCheck={false}
                aria-label={t('diagnostics.trace')}
              />
              <Button type="submit" size="sm" variant="secondary" disabled={!traceInput.trim()}>
                {t('diagnostics.query')}
              </Button>
              {submittedTrace ? (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setSubmittedTrace(null)
                    setTraceInput('')
                  }}
                  aria-label={t('diagnostics.clear')}
                >
                  <X /> {t('diagnostics.clear')}
                </Button>
              ) : null}
            </form>
            {submittedTrace ? (
              trace.isLoading ? (
                <Skeleton className="h-16" />
              ) : traceRows.length === 0 ? (
                <EmptyState compact icon={<ScrollText />} title={t('diagnostics.noTrace')} />
              ) : (
                <div className="max-h-[220px] overflow-y-auto rounded-lg border border-border bg-surface-2">
                  {traceRows.map((row, index) => (
                    <LogLine key={`trace-${index}`} row={row} />
                  ))}
                </div>
              )
            ) : (
              <div className="rounded-lg border border-dashed border-border px-3 py-2 text-[11px] text-fg-subtle">
                {t('diagnostics.traceHint')}
              </div>
            )}
          </section>

          <section className="flex min-h-0 flex-col gap-2">
            <SectionTitle
              hint={`${rows.length}`}
              actions={
                <Button
                  size="icon-xs"
                  variant="ghost"
                  onClick={() => void logs.refetch()}
                  aria-label={t('common.refresh')}
                >
                  <RefreshCw />
                </Button>
              }
            >
              {t('diagnostics.logs')}
            </SectionTitle>
            <div className="flex flex-wrap items-center gap-1">
              {LOG_CATEGORIES.map((value) => (
                <button
                  key={value}
                  type="button"
                  onClick={() => setCategory(value)}
                  className={cn(
                    'rounded-md px-2 py-1 font-mono text-[11px] transition-colors',
                    category === value
                      ? 'bg-surface-3 text-fg'
                      : 'text-fg-subtle hover:bg-surface-2 hover:text-fg-muted',
                  )}
                  aria-pressed={category === value}
                >
                  {value}
                </button>
              ))}
            </div>
            <div className="min-h-[180px] max-h-[300px] overflow-y-auto rounded-lg border border-border bg-surface-2">
              {logs.isLoading ? (
                <Skeleton className="m-2 h-24" />
              ) : rows.length === 0 ? (
                <div className="px-3 py-8 text-center text-[11px] text-fg-subtle">
                  {t('diagnostics.noLogs')}
                </div>
              ) : (
                rows.map((row, index) => <LogLine key={`${category}-${index}`} row={row} />)
              )}
            </div>
            <div className="text-[10px] text-fg-subtle">
              {t('diagnostics.crashCount')}: {crashes.data?.length ?? 0}
            </div>
          </section>
        </DialogBody>

        <DialogFooter>
          <Button
            variant="ghost"
            onClick={() =>
              void Promise.all([
                info.refetch(),
                stats.refetch(),
                runtime.refetch(),
                logs.refetch(),
                crashes.refetch(),
              ])
            }
          >
            <RefreshCw /> {t('common.refresh')}
          </Button>
          <Button onClick={() => onOpenChange(false)}>{t('common.close')}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function Fact({
  icon,
  label,
  value,
  tone,
}: {
  icon: ReactNode
  label: string
  value: string
  tone?: 'success' | 'danger'
}) {
  return (
    <div className="rounded-lg border border-border bg-surface-2 px-3 py-2">
      <div className="flex items-center gap-1 text-[10px] uppercase tracking-[0.12em] text-fg-subtle">
        {icon}
        {label}
      </div>
      <div className="mt-1 truncate text-[var(--font-size-sm)] text-fg-muted" title={value}>
        {tone ? <Badge variant={tone}>{value}</Badge> : value}
      </div>
    </div>
  )
}

function LogLine({ row }: { row: Json }) {
  const level = String(row.level ?? 'info')
  const tone =
    level === 'error' || level === 'critical'
      ? 'danger'
      : level === 'warn' || level === 'warning'
        ? 'warning'
        : 'outline'
  const detail = Object.fromEntries(
    Object.entries(row).filter(
      ([key]) => !['ts', 'side', 'cat', 'event', 'level', 'pid'].includes(key),
    ),
  )
  const summary = Object.keys(detail).length ? JSON.stringify(detail) : ''
  return (
    <div className="flex items-start gap-2 border-b border-border/60 px-2.5 py-1.5 font-mono text-[10px] last:border-0">
      <span className="w-[64px] shrink-0 tabular-nums text-fg-subtle">
        {formatTime(String(row.ts ?? ''), true)}
      </span>
      <Badge variant={tone} className="shrink-0 uppercase">
        {level}
      </Badge>
      <div className="min-w-0 flex-1">
        <div className="truncate text-fg-muted" title={String(row.event ?? '')}>
          {String(row.side ?? '')} · {String(row.event ?? '')}
        </div>
        {summary ? (
          <div className="truncate text-fg-subtle" title={summary}>
            {summary}
          </div>
        ) : null}
      </div>
    </div>
  )
}
