import { useCallback, useMemo, useState } from 'react'
import { ArrowRight, Pause, Play, RefreshCw, Square, UsersRound, Zap } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { ReactFlowProvider } from '@xyflow/react'
import { api } from '../../api/endpoints'
import {
  useCollaborations,
  useSessionCollaborations,
  useSessionMemorySpaces,
  useSessions,
  qk,
} from '../../api/queries'
import type { Collaboration, Session } from '../../api/types'
import { useT } from '../../lib/i18n'
import { cn } from '../../lib/utils'
import { Badge, toneForStatus } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { EmptyState } from '../../components/ui/empty-state'
import { ConfirmDialog } from '../groups/ConfirmDialog'
import { intentSignalTone, openIntentSignals } from '../groups/group-utils'
import { CollaborationDialog } from './CollaborationDialog'
import {
  TopologyCanvas,
  type TopologyCanvasProps,
} from './TopologyCanvas'
import {
  buildTopologyEdges,
  circleLayout,
  decodeLayout,
  directionArrow,
  encodeLayout,
  sessionModelName,
  type Layout,
  type Position,
} from './topology-utils'

const LAYOUT_KEY = 'topology.layout'

function useTopologyLayout(sessionIds: string[]) {
  const query = useQuery({
    queryKey: ['setting', LAYOUT_KEY],
    queryFn: () => api.setting(LAYOUT_KEY),
    staleTime: 60_000,
  })
  const [overrides, setOverrides] = useState<Layout>({})

  // Persisted layout is the base; drags only write overrides, so a settings
  // reload never fights with in-flight edits.
  const positions = useMemo(() => {
    const base = query.data ? decodeLayout(query.data.value, sessionIds) : {}
    return { ...base, ...overrides }
  }, [query.data, sessionIds, overrides])

  // Debounced persistence: dragging fires many position changes.
  const persist = useCallback((layout: Layout) => {
    window.setTimeout(() => {
      api.setSetting(LAYOUT_KEY, encodeLayout(layout)).catch(() => {
        // Layout is cosmetic; a failed save must not break the canvas.
      })
    }, 700)
  }, [])

  const onMoveWithSave = useCallback(
    (id: string, position: Position) => {
      persist({ ...positions, [id]: position })
      setOverrides((current) => ({ ...current, [id]: position }))
    },
    [positions, persist],
  )

  const applyLayout = useCallback((layout: Layout) => {
    setOverrides(layout)
    api.setSetting(LAYOUT_KEY, encodeLayout(layout)).catch(() => {})
  }, [])

  return { positions, onMove: onMoveWithSave, applyLayout }
}

export function TopologyPage() {
  return (
    <ReactFlowProvider>
      <TopologyWorkspace />
    </ReactFlowProvider>
  )
}

function TopologyWorkspace() {
  const t = useT()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const sessionsQuery = useSessions(true)
  const collaborationsQuery = useCollaborations()
  const sessions = useMemo(() => sessionsQuery.data ?? [], [sessionsQuery.data])
  const collaborations = useMemo(() => collaborationsQuery.data ?? [], [collaborationsQuery.data])

  const { positions, onMove, applyLayout } = useTopologyLayout(
    sessions.map((session) => session.id),
  )

  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null)
  const [selectedCollabId, setSelectedCollabId] = useState<string | null>(null)

  const edgeQueries = useQueries({
    queries: collaborations.map((collab) => ({
      queryKey: qk.edges(collab.id),
      queryFn: () => api.collaborationEdges(collab.id).then((r) => r.items),
      staleTime: 5_000,
    })),
  })
  const edgesByCollab = useMemo(
    () =>
      Object.fromEntries(
        collaborations.map((collab, index) => [collab.id, edgeQueries[index]?.data ?? []]),
      ),
    [collaborations, edgeQueries],
  )

  const topologyEdges = useMemo(
    () => buildTopologyEdges(collaborations, edgesByCollab, selectedCollabId),
    [collaborations, edgesByCollab, selectedCollabId],
  )

  const [connectMode, setConnectMode] = useState(false)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [presetFrom, setPresetFrom] = useState<string | null>(null)
  const [presetTo, setPresetTo] = useState<string | null>(null)
  const [actionNote, setActionNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirmAction, setConfirmAction] = useState<'stop' | 'finish' | null>(null)

  const selectedSession = useMemo(
    () => sessions.find((session) => session.id === selectedSessionId) ?? null,
    [sessions, selectedSessionId],
  )
  const selectedCollab = useMemo(
    () => collaborations.find((collab) => collab.id === selectedCollabId) ?? null,
    [collaborations, selectedCollabId],
  )
  const sessionCollabsQuery = useSessionCollaborations(selectedSessionId)
  const memoryQuery = useSessionMemorySpaces(selectedSessionId)

  const sessionsById = useMemo(() => new Map(sessions.map((session) => [session.id, session])), [sessions])

  const openWorkbench = (id: string) => navigate(`/workbench/${id}`)

  const startConnect = (from: string, to: string) => {
    setPresetFrom(from)
    setPresetTo(to)
    setSelectedCollabId(null)
    setDialogOpen(true)
  }

  const autoLayout = () => {
    applyLayout(circleLayout(sessions.map((session) => session.id)))
  }

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: qk.collaborations })
    void queryClient.invalidateQueries({ queryKey: qk.sessions(true) })
  }

  const stopSession = async (session: Session) => {
    setBusy(true)
    try {
      await api.stopSession(session.id)
      await queryClient.invalidateQueries({ queryKey: qk.sessions(true) })
    } finally {
      setBusy(false)
    }
  }

  const collabAction = async (action: 'pause' | 'resume' | 'stop' | 'finish') => {
    const collab = selectedCollab
    if (!collab || busy) return
    setBusy(true)
    setActionNote(null)
    try {
      if (action === 'pause') await api.pauseCollaboration(collab.id)
      else if (action === 'resume') await api.resumeCollaboration(collab.id)
      else if (action === 'stop') await api.stopCollaboration(collab.id, t('topology.collab.stopReason'))
      else {
        const result = await api.finishCollaboration(collab.id, t('topology.collab.finishReason'))
        const status = String(result.status ?? '')
        const note = String(result.note ?? '')
        const failure = String(result.error ?? '')
        setActionNote(
          status === 'ok'
            ? note || t('topology.collab.finishedNote')
            : failure || `${t('topology.collab.finishFailed')}: ${status}`,
        )
      }
      await queryClient.invalidateQueries({ queryKey: qk.collaborations })
      if (selectedSessionId) {
        await queryClient.invalidateQueries({ queryKey: qk.sessionCollaborations(selectedSessionId) })
      }
    } finally {
      setBusy(false)
    }
  }

  const canvasProps: TopologyCanvasProps = {
    sessions,
    edges: topologyEdges,
    layout: positions,
    selectedSessionId,
    connectMode,
    onMove,
    onSelectNode: (id) => {
      setSelectedSessionId(id)
      setSelectedCollabId(null)
      setActionNote(null)
    },
    onConnect: startConnect,
  }

  const incoming = topologyEdges.filter((edge) => edge.target === selectedSessionId).length
  const outgoing = topologyEdges.filter((edge) => edge.source === selectedSessionId).length

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-[var(--page-pad)] py-3">
        <div className="min-w-0">
          <h1 className="truncate text-[var(--font-size-2xl)] font-semibold tracking-[-0.01em] text-fg">
            {t('topology.title')}
          </h1>
          <p className="mt-0.5 text-[var(--font-size-sm)] text-fg-muted">
            {t('topology.subtitle', {
              nodes: sessions.length,
              collabs: collaborations.length,
              edges: topologyEdges.length,
            })}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <Button
            size="sm"
            variant={connectMode ? 'default' : 'secondary'}
            onClick={() => setConnectMode((value) => !value)}
            aria-pressed={connectMode}
          >
            <Zap size={14} /> {t('topology.connectMode')}
          </Button>
          <Button size="sm" variant="secondary" onClick={autoLayout} disabled={sessions.length === 0}>
            {t('topology.autoLayout')}
          </Button>
          <Button size="sm" variant="ghost" onClick={refresh} aria-label={t('topology.refresh')}>
            <RefreshCw size={14} />
          </Button>
        </div>
      </header>

      {sessions.length === 0 ? (
        <div className="flex flex-1 items-center justify-center">
          <EmptyState
            icon={<UsersRound />}
            title={t('topology.empty.title')}
            hint={t('topology.empty.hint')}
            action={
              <Button onClick={() => navigate('/workbench')}>{t('topology.empty.action')}</Button>
            }
          />
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-3 p-3 md:flex-row">
          <div className="min-h-[420px] min-w-0 flex-1 overflow-hidden rounded-xl border border-border bg-canvas">
            <TopologyCanvas {...canvasProps} />
          </div>

          <aside className="w-full shrink-0 overflow-y-auto rounded-xl border border-border bg-surface-1 p-4 md:w-[320px]">
            {selectedCollab ? (
              <CollaborationPanel
                collab={selectedCollab}
                nameOf={(id) => sessionsById.get(id)?.name ?? id}
                busy={busy}
                actionNote={actionNote}
                onAction={(action) => {
                  if (action === 'stop' || action === 'finish') setConfirmAction(action)
                  else void collabAction(action)
                }}
                onViewInitiator={() => {
                  const initiator = sessionsById.get(selectedCollab.initiator_session_id ?? '')
                  setSelectedCollabId(null)
                  setSelectedSessionId(initiator?.id ?? null)
                }}
              />
            ) : selectedSession ? (
              <SessionPanel
                session={selectedSession}
                incoming={incoming}
                outgoing={outgoing}
                relatedCollabs={sessionCollabsQuery.data ?? []}
                nameOf={(id) => sessionsById.get(id)?.name ?? id}
                memoryLoading={memoryQuery.isLoading}
                memoryRows={memoryQuery.data ?? []}
                busy={busy}
                onOpenWorkbench={() => openWorkbench(selectedSession.id)}
                onStop={() => void stopSession(selectedSession)}
              />
            ) : (
              <CollaborationList
                collaborations={collaborations}
                nameOf={(id) => sessionsById.get(id)?.name ?? id}
                onSelect={(id) => {
                  setSelectedCollabId(id)
                  setSelectedSessionId(null)
                }}
              />
            )}
          </aside>
        </div>
      )}

      <CollaborationDialog
        key={`${presetFrom}:${presetTo}`}
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        sessions={sessions}
        presetFrom={presetFrom}
        presetTo={presetTo}
        onCreated={(id) => {
          setDialogOpen(false)
          setSelectedCollabId(id)
          setSelectedSessionId(null)
          void queryClient.invalidateQueries({ queryKey: qk.collaborations })
          void queryClient.invalidateQueries({ queryKey: qk.edges(id) })
        }}
      />

      <ConfirmDialog
        open={confirmAction !== null}
        title={confirmAction === 'stop' ? t('topology.collab.confirmStopTitle') : t('topology.collab.confirmFinishTitle')}
        description={
          confirmAction === 'stop'
            ? t('topology.collab.confirmStop')
            : t('topology.collab.confirmFinish')
        }
        confirmLabel={confirmAction === 'stop' ? t('topology.collab.stop') : t('topology.collab.finish')}
        busy={busy}
        onConfirm={() => {
          const action = confirmAction
          setConfirmAction(null)
          if (action) void collabAction(action)
        }}
        onOpenChange={(open) => {
          if (!open) setConfirmAction(null)
        }}
      />
    </div>
  )
}

function SessionPanel({
  session,
  incoming,
  outgoing,
  relatedCollabs,
  nameOf,
  memoryLoading,
  memoryRows,
  busy,
  onOpenWorkbench,
  onStop,
}: {
  session: Session
  incoming: number
  outgoing: number
  relatedCollabs: Collaboration[]
  nameOf: (id: string) => string
  memoryLoading: boolean
  memoryRows: Array<{ title: string; spaceId: string; count: number }>
  busy: boolean
  onOpenWorkbench: () => void
  onStop: () => void
}) {
  const t = useT()
  return (
    <div className="flex flex-col gap-3">
      <div>
        <div className="flex items-center gap-2">
          <span className={cn('size-2 rounded-full', statusDot(toneForStatus(session.status)))} />
          <h2 className="min-w-0 truncate text-sm font-semibold text-fg">{session.name}</h2>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <Badge variant="accent">{session.adapter_type}</Badge>
          <Badge variant={toneForStatus(session.status)}>{session.status}</Badge>
          {session.memory_enabled ? <Badge variant="info">{t('session.memoryOn')}</Badge> : null}
          {session.archived ? <Badge variant="neutral">{t('session.archived')}</Badge> : null}
        </div>
      </div>

      <dl className="grid gap-x-4 gap-y-1.5 text-xs">
        <Row label={t('topology.node.model')} value={sessionModelName(session)} />
        <Row label={t('topology.node.workspace')} value={session.workspace_path || '—'} />
        <Row label={t('topology.node.id')} value={session.id} mono />
        <Row label={t('topology.node.degree')} value={`${incoming} / ${outgoing}`} />
        <Row
          label={t('topology.node.relatedCollabs')}
          value={relatedCollabs.length === 0 ? '—' : String(relatedCollabs.length)}
        />
      </dl>

      {relatedCollabs.length > 0 ? (
        <div className="flex flex-col gap-1">
          {relatedCollabs.slice(0, 4).map((collab) => (
            <div key={collab.id} className="truncate text-[11px] text-fg-subtle">
              {collab.status ?? 'unknown'} · {nameOf(collab.initiator_session_id ?? '')} {directionArrow(collab.direction)}{' '}
              {nameOf(collab.partner_session_id ?? '')}
            </div>
          ))}
        </div>
      ) : null}

      <div>
        <h3 className="text-xs font-semibold text-fg">{t('topology.node.memory')}</h3>
        {memoryLoading ? (
          <p className="mt-1 text-xs text-fg-subtle">{t('topology.node.loading')}</p>
        ) : memoryRows.length === 0 ? (
          <p className="mt-1 text-xs text-fg-subtle">{t('topology.node.noMemory')}</p>
        ) : (
          <div className="mt-1 flex flex-col gap-1">
            {memoryRows.map((row) => (
              <a
                key={row.spaceId}
                href={`/memory/${row.spaceId}`}
                className="flex items-center justify-between gap-2 rounded-md border border-border bg-surface-2 px-2.5 py-1.5 text-xs hover:border-border-strong"
              >
                <span className="min-w-0 truncate text-fg">{row.title}</span>
                <span className="shrink-0 text-fg-subtle">
                  {t('topology.node.entries', { count: row.count })}
                </span>
              </a>
            ))}
          </div>
        )}
      </div>

      <div className="flex items-center gap-2">
        <Button className="flex-1" onClick={onOpenWorkbench}>
          {t('topology.node.openWorkbench')}
        </Button>
        <Button
          variant="danger-ghost"
          disabled={busy || !(session.status === 'running' || session.status === 'tool')}
          onClick={onStop}
        >
          <Square size={13} /> {t('topology.node.stop')}
        </Button>
      </div>
    </div>
  )
}

function CollaborationPanel({
  collab,
  nameOf,
  busy,
  actionNote,
  onAction,
  onViewInitiator,
}: {
  collab: Collaboration
  nameOf: (id: string) => string
  busy: boolean
  actionNote: string | null
  onAction: (action: 'pause' | 'resume' | 'stop' | 'finish') => void
  onViewInitiator: () => void
}) {
  const t = useT()
  const status = collab.status ?? 'unknown'
  const running = status === 'running'
  const paused = status === 'paused'
  const openSignals = openIntentSignals(collab.intent_signals)
  const openSignal = collab.open_intent_signal ?? openSignals[0] ?? null
  return (
    <div className="flex flex-col gap-3">
      <div>
        <h2 className="text-sm font-semibold text-fg">{t('topology.collab.title')}</h2>
        <p className="mt-1 text-xs text-fg-muted">
          {nameOf(collab.initiator_session_id ?? '')}{' '}
          {directionArrow(collab.direction)} {nameOf(collab.partner_session_id ?? '')}
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <Badge variant={toneForStatus(status)}>{status}</Badge>
          <Badge variant="neutral">{collab.mode ?? 'relay'}</Badge>
          <Badge variant="accent">
            {collab.direction === 'two_way' ? t('topology.direction.twoWay') : t('topology.direction.oneWay')}
          </Badge>
        </div>
      </div>

      <dl className="grid gap-x-4 gap-y-1.5 text-xs">
        <Row label={t('topology.collab.deliveries')} value={`${collab.deliveries ?? 0}/${collab.max_deliveries ?? '—'}`} />
        <Row label={t('topology.collab.task')} value={collab.task_id ? String(collab.task_id) : '—'} />
        <Row label={t('topology.collab.objective')} value={collab.objective || '—'} />
        <Row label={t('topology.collab.endedReason')} value={String(collab.ended_reason ?? '—')} />
        <Row label={t('topology.collab.id')} value={collab.id} mono />
      </dl>

      {openSignal ? (
        <div
          data-collab-intent-signal={openSignal.kind}
          className="rounded-md border border-warning/40 bg-warning-dim px-2.5 py-2 text-xs"
        >
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={intentSignalTone(openSignal.kind)}>{openSignal.kind}</Badge>
            <span className="font-medium text-fg">
              {t('topology.collab.intentTitle')}
            </span>
          </div>
          {openSignal.reason ? (
            <p className="mt-1 break-words text-fg-muted">{openSignal.reason}</p>
          ) : null}
          <p className="mt-1 text-[10px] text-fg-subtle">
            {openSignal.kind === 'handoff'
              ? t('topology.collab.intentHandoffHint')
              : t('topology.collab.intentPausedHint')}
          </p>
        </div>
      ) : null}

      {actionNote ? (
        <p className="rounded-md border border-border bg-surface-2 px-2.5 py-2 text-xs text-fg-muted">
          {actionNote}
        </p>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        {running ? (
          <Button variant="secondary" disabled={busy} onClick={() => onAction('pause')}>
            <Pause size={13} /> {t('topology.collab.pause')}
          </Button>
        ) : null}
        {paused ? (
          <Button disabled={busy} onClick={() => onAction('resume')}>
            <Play size={13} /> {t('topology.collab.resume')}
          </Button>
        ) : null}
        {(running || paused) && (
          <>
            <Button variant="danger-ghost" disabled={busy} onClick={() => onAction('stop')}>
              <Square size={13} /> {t('topology.collab.stop')}
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => onAction('finish')}>
              {t('topology.collab.finish')}
            </Button>
          </>
        )}
        <Button variant="ghost" onClick={onViewInitiator}>
          {t('topology.collab.viewInitiator')}
        </Button>
      </div>
    </div>
  )
}

function CollaborationList({
  collaborations,
  nameOf,
  onSelect,
}: {
  collaborations: Collaboration[]
  nameOf: (id: string) => string
  onSelect: (id: string) => void
}) {
  const t = useT()
  return (
    <div className="flex flex-col gap-3">
      <div>
        <h2 className="text-sm font-semibold text-fg">{t('topology.select.title')}</h2>
        <p className="mt-1 text-xs text-fg-subtle">{t('topology.select.hint')}</p>
      </div>
      {collaborations.length === 0 ? (
        <p className="text-xs text-fg-subtle">{t('topology.noCollabs')}</p>
      ) : (
        <div className="flex flex-col gap-1.5">
          {collaborations.map((collab) => (
            <button
              key={collab.id}
              type="button"
              onClick={() => onSelect(collab.id)}
              className="rounded-lg border border-border bg-surface-2 px-2.5 py-2 text-left transition-colors hover:border-border-strong"
            >
              <span className="flex items-center gap-1.5 text-xs font-medium text-fg">
                <ArrowRight size={12} className="text-fg-subtle" />
                <span className="min-w-0 truncate">
                  {nameOf(collab.initiator_session_id ?? '')} → {nameOf(collab.partner_session_id ?? '')}
                </span>
              </span>
              <span className="mt-0.5 block truncate text-[10px] text-fg-subtle">
                {collab.status} · {collab.mode} · {collab.deliveries ?? 0}/{collab.max_deliveries ?? '—'}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

function Row({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex items-start gap-2">
      <span className="w-16 shrink-0 text-fg-subtle">{label}</span>
      <span className={cn('min-w-0 break-words text-fg', mono && 'font-mono text-[10px]')}>{value}</span>
    </div>
  )
}

function statusDot(tone: string): string {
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
