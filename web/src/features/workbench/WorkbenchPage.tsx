import { AlertTriangle, ArrowRight, Copy, FolderOpen, MessageCircleQuestion, RefreshCw, ScrollText, Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import {
  flattenMessages,
  useConversationMessages,
  useSessionContext,
  useSessionEvents,
} from '../../api/queries'
import type { UnifiedMessage } from '../../api/types'
import { useT } from '../../lib/i18n'
import { copyText, isRunningStatus } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
import { useCanvasStore } from '../../stores/canvas'
import { useEventsStore } from '../../stores/events'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { LoadingBlock } from '../../components/ui/spinner'
import { Composer } from './Composer'
import { InspectorPanel } from './InspectorPanel'
import { CanvasPanel } from '../canvas/CanvasPanel'
import { RightDock } from '../canvas/RightDock'
import { MessageDetailDialog } from './MessageDetailDialog'
import { MessageTimeline } from './MessageTimeline'

export function WorkbenchPage() {
  const t = useT()
  const navigate = useNavigate()
  const params = useParams()
  const queryClient = useQueryClient()
  const sessions = useAppStore((state) => state.sessions)
  const selectedId = useAppStore((state) => state.selectedSessionId)
  const selectSession = useAppStore((state) => state.selectSession)
  const inspectorVisible = useAppStore((state) => state.prefs.inspectorVisible)
  const canvasForced = useCanvasStore((state) =>
    selectedId ? Boolean(state.canvasForcedBySession[selectedId]) : false,
  )
  const live = useAppStore((state) => (selectedId ? state.live[selectedId] : undefined))
  const storedError = useAppStore((state) => (selectedId ? state.errors[selectedId] : undefined))
  const workspacePrompt = useAppStore((state) => state.workspacePrompt)
  const setWorkspacePrompt = useAppStore((state) => state.setWorkspacePrompt)
  const openDialog = useAppStore((state) => state.openDialog)
  const pushToast = useAppStore((state) => state.pushToast)
  const statusOverrides = useEventsStore((state) => state.messageStatus)
  const [detailMessage, setDetailMessage] = useState<UnifiedMessage | null>(null)

  const routeId = params.sessionId ?? null
  useEffect(() => {
    if (routeId && routeId !== selectedId) selectSession(routeId)
  }, [routeId, selectedId, selectSession])

  const activeId = routeId ?? selectedId
  const session = sessions.find((item) => item.id === activeId) ?? null
  // A persisted route may point at a deleted session; wait for the real list
  // before querying its conversation to avoid a 404 burst on boot.
  const conversationId = activeId && session ? `direct:${activeId}` : null
  const context = useSessionContext(activeId)
  const messagesQuery = useConversationMessages(conversationId, 60)
  const messages = flattenMessages(messagesQuery.data?.pages)
  const events = useSessionEvents(activeId, 200)
  const error = storedError ?? context.data?.latest_error ?? null
  const running = isRunningStatus(session?.status) || Boolean(live?.running)
  const requireWorkspace = workspacePrompt?.sessionId === activeId

  const retry = async () => {
    if (!activeId) return
    try {
      await api.retryTurn(activeId, error?.turn_id)
      await queryClient.invalidateQueries({ queryKey: ['errors', activeId] })
      await queryClient.invalidateQueries({ queryKey: ['sessions'] })
      pushToast({ kind: 'info', title: '已重试' })
    } catch (err) {
      pushToast({ kind: 'error', title: t('toast.failed'), detail: `${err}` })
    }
  }

  const continueTurn = async () => {
    if (!activeId) return
    try {
      await api.continueTurn(activeId)
      pushToast({ kind: 'info', title: '已继续' })
    } catch (err) {
      pushToast({ kind: 'error', title: t('toast.failed'), detail: `${err}` })
    }
  }

  if (!activeId) {
    return (
      <div className="flex h-full items-center justify-center px-6">
        <div className="max-w-[420px] text-center">
          <div className="mx-auto mb-4 flex size-12 items-center justify-center rounded-xl border border-[var(--accent-border)] bg-accent-dim text-accent">
            <Sparkles size={22} />
          </div>
          <h2 className="text-[var(--font-size-xl)] font-semibold text-fg">{t('chat.empty.title')}</h2>
          <p className="mt-1.5 text-[var(--font-size-sm)] leading-relaxed text-fg-muted">
            {t('chat.empty.hint')}
          </p>
          <div className="mt-4 flex items-center justify-center gap-2">
            <Button onClick={() => openDialog('new-session')}>{t('session.new')}</Button>
            <Button variant="ghost" onClick={() => navigate('/groups')}>
              {t('nav.groups')} <ArrowRight />
            </Button>
          </div>
        </div>
      </div>
    )
  }

  const openQuestion = context.data?.open_question ?? null
  const questionText = String(openQuestion?.details?.question ?? openQuestion?.reason ?? '')
  const questionDetails = String(openQuestion?.details?.details ?? '')

  const showBanners = requireWorkspace || Boolean(error) || Boolean(openQuestion)

  return (
    <div className="flex h-full min-h-0">
      <div className="flex min-w-0 flex-1 flex-col">
        {showBanners ? (
          <div className="shrink-0 px-4 pt-3">
            <div className="mx-auto flex w-full max-w-[880px] flex-col gap-2">
              {requireWorkspace ? (
                <div className="flex items-start gap-2 rounded-lg border border-warning/35 bg-warning-dim px-3 py-2.5">
                  <FolderOpen size={15} className="mt-0.5 shrink-0 text-warning" />
                  <div className="min-w-0 flex-1">
                    <div className="text-[var(--font-size-sm)] font-medium text-fg">
                      {t('session.workspaceRequired')}
                    </div>
                    <div className="mt-0.5 text-[11px] text-fg-muted">
                      {t('session.workspaceRequiredHint')}
                    </div>
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => openDialog('workspace-picker', { sessionId: activeId })}
                  >
                    {t('session.selectWorkspace')}
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setWorkspacePrompt(null)}>
                    {t('common.close')}
                  </Button>
                </div>
              ) : null}

              {openQuestion ? (
                <div
                  data-open-question="true"
                  className="rounded-lg border border-warning/35 bg-warning-dim px-3.5 py-3"
                >
                  <div className="flex items-start gap-2">
                    <MessageCircleQuestion size={15} className="mt-0.5 shrink-0 text-warning" />
                    <div className="min-w-0 flex-1">
                      <div className="text-[var(--font-size-sm)] font-semibold text-fg">
                        {t('chat.question.title')}
                      </div>
                      <div className="mt-1 whitespace-pre-wrap break-words text-[var(--font-size-sm)] leading-relaxed text-fg">
                        {questionText}
                      </div>
                      {questionDetails ? (
                        <div className="mt-1 whitespace-pre-wrap break-words text-[11px] leading-relaxed text-fg-muted">
                          {questionDetails}
                        </div>
                      ) : null}
                      <div className="mt-1 text-[11px] text-fg-muted">
                        {t('chat.question.hint')}
                      </div>
                    </div>
                  </div>
                </div>
              ) : null}

              {error ? (
                <div className="rounded-lg border border-danger/35 bg-danger-dim px-3.5 py-3">
                  <div className="flex items-start gap-2">
                    <AlertTriangle size={15} className="mt-0.5 shrink-0 text-danger" />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[var(--font-size-sm)] font-semibold text-fg">
                          {t('chat.error.title')}
                        </span>
                        {error.code ? <Badge variant="danger">{error.code}</Badge> : null}
                        {error.category ? <Badge variant="outline">{error.category}</Badge> : null}
                      </div>
                      <div className="mt-1 whitespace-pre-wrap break-words text-[var(--font-size-sm)] leading-relaxed text-fg-muted">
                        {error.message}
                      </div>
                      {error.trace_id ? (
                        <button
                          type="button"
                          className="mt-1.5 inline-flex items-center gap-1 font-mono text-[10px] text-fg-subtle hover:text-fg"
                          onClick={() => {
                            void copyText(error.trace_id ?? '')
                            pushToast({ kind: 'success', title: t('toast.copied'), detail: error.trace_id })
                          }}
                        >
                          <Copy size={10} /> trace {error.trace_id}
                        </button>
                      ) : null}
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Button size="sm" variant="secondary" onClick={() => void retry()}>
                        <RefreshCw /> {t('chat.error.retry')}
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => void continueTurn()}>
                        {t('chat.error.continue')}
                      </Button>
                      {error.trace_id ? (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => openDialog('diagnostics', { traceId: error.trace_id })}
                        >
                          <ScrollText /> {t('chat.error.trace')}
                        </Button>
                      ) : null}
                    </div>
                  </div>
                </div>
              ) : null}
            </div>
          </div>
        ) : null}

        <div className="min-h-0 flex-1">
          {!session && !context.data ? (
            <LoadingBlock label={t('common.loading')} className="h-full" />
          ) : (
            <MessageTimeline
              key={activeId}
              messages={messages}
              events={events.data ?? []}
              live={live}
              statusOverrides={statusOverrides}
              isLoading={messagesQuery.isLoading}
              hasOlder={Boolean(messagesQuery.hasNextPage)}
              isFetchingOlder={messagesQuery.isFetchingNextPage}
              onLoadOlder={() => {
                if (messagesQuery.hasNextPage && !messagesQuery.isFetchingNextPage) {
                  void messagesQuery.fetchNextPage()
                }
              }}
              onOpenMessage={setDetailMessage}
            />
          )}
        </div>

        <Composer sessionId={activeId} running={running} />
      </div>

      {inspectorVisible || canvasForced ? (
        <RightDock
          sessionId={activeId}
          inspector={<InspectorPanel sessionId={activeId} live={live} />}
          canvas={<CanvasPanel sessionId={activeId} />}
        />
      ) : null}

      <MessageDetailDialog
        message={detailMessage}
        open={Boolean(detailMessage)}
        onOpenChange={(open) => {
          if (!open) setDetailMessage(null)
        }}
      />
    </div>
  )
}
