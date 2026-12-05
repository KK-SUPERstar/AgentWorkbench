import type { QueryClient } from '@tanstack/react-query'
import type { Json, LiveTool, RuntimeEvent, TurnError, UnifiedMessage } from '../api/types'
import { qk } from '../api/queries'
import { useAppStore } from '../stores/app'
import { useEventsStore } from '../stores/events'
import { useCanvasStore } from '../stores/canvas'
import type { MessageStatusEntry } from '../stores/events'

interface DispatcherOptions {
  queryClient: QueryClient
}

/**
 * Event dispatch mirrors the Flutter AppStore semantics:
 * live text overlays are rebuilt from events, all persistent truth is
 * re-read from REST (TanStack Query invalidation), never patched by hand.
 */
export function createEventDispatcher({ queryClient }: DispatcherOptions) {
  const store = useAppStore.getState
  const events = useEventsStore.getState

  const invalidateTimers = new Map<string, ReturnType<typeof setTimeout>>()

  function invalidate(queryKey: readonly unknown[], delay = 150) {
    const key = queryKey.join('|')
    if (invalidateTimers.has(key)) return
    invalidateTimers.set(
      key,
      setTimeout(() => {
        invalidateTimers.delete(key)
        queryClient.invalidateQueries({ queryKey })
      }, delay),
    )
  }

  function invalidateSession(sessionId: string | null | undefined) {
    invalidate(['sessions'], 120)
    if (!sessionId) return
    if (sessionId === store().selectedSessionId) {
      invalidate(qk.context(sessionId), 200)
      invalidate(qk.metrics(sessionId), 300)
      invalidate(qk.errors(sessionId), 200)
      invalidate(qk.index(sessionId), 200)
    }
  }

  function invalidateMessages(conversationId: string | null | undefined, delay = 100) {
    if (!conversationId) return
    invalidate(qk.messages(conversationId), delay)
  }

  function handleMessageEvent(kind: string, data: Json, sessionId: string | null | undefined) {
    const messageId = asString(data.message_id)
    const conversationId = asString(data.conversation_id)
    const sequence = typeof data.sequence === 'number' ? data.sequence : undefined
    const status =
      asString(data.status) ??
      (kind === 'message.failed'
        ? 'failed'
        : kind === 'message.completed'
          ? 'completed'
          : kind === 'message.cancelled'
            ? 'cancelled'
            : kind === 'message.delivered'
              ? 'delivered'
              : kind === 'message.processing'
                ? 'processing'
                : kind === 'message.retrying'
                  ? 'retrying'
                  : 'created')
    if (messageId) {
      const entry: MessageStatusEntry = {
        messageId,
        conversationId,
        sequence,
        status,
        stage: asString(data.stage) ?? undefined,
        error: asString(data.error) ?? null,
        updatedAt: Date.now(),
      }
      events().setMessageStatus(entry)
    }
    invalidateMessages(conversationId)
    if (kind === 'message.completed' || kind === 'message.failed') {
      invalidateSession(sessionId)
      invalidate(['tasks'], 300)
      invalidate(qk.groups, 300)
    }
    if (kind === 'message.retrying') {
      invalidate(qk.recovery, 200)
    }
  }

  function handleGroupEvent(data: Json) {
    const groupId = asString(data.group_id)
    invalidate(qk.groups, 120)
    if (groupId) {
      invalidate(qk.group(groupId), 150)
      invalidate(qk.groupProgress(groupId), 150)
    }
    const status = asString(data.status)
    if (!groupId || !status) return
    const notices: Record<string, string> = {
      interjection_queued: '插话已排队：当前轮次结束后优先处理',
      interjection_interrupt: '已打断当前发言并插入你的消息',
      interjection_deferred: '当前没有运行中的轮次，插话已排队到下一棒',
      relay_skipped: `接力被跳过：${asString(data.reason) ?? '未知原因'}`,
      mention: '点名插话：被 @ 的成员会补充一次发言',
      mention_return: '点名补充发言结束，接力回到原位置',
      retry_backoff: `执行失败，正在进行第 ${data.attempt ?? 1} 次重试`,
      retry_skipped: `失败重试被跳过：${asString(data.reason) ?? '未知原因'}`,
      relay_waiting: `人工线路已到末端：${asString(data.reason) ?? '等待人工处理'}`,
      routes_updated: '群组人工传递编排已更新',
    }
    const text = notices[status]
    if (text) {
      useEventsStore.getState().addNotice(groupId, status, text)
    }
    if (status === 'relay') {
      invalidate(qk.collaborations, 100)
      invalidate(['sessions'], 200)
    }
  }

  function handleTurnEvent(kind: string, data: Json, sessionId: string) {
    const selected = store().selectedSessionId
    const turnId = asString(data.turn_id)
    switch (kind) {
      case 'turn_started': {
        store().startLive(sessionId, turnId)
        store().setError(sessionId, null)
        store().patchLive(sessionId, { status: 'running' })
        invalidateSession(sessionId)
        invalidate(qk.events(sessionId), 400)
        break
      }
      case 'assistant_delta': {
        const delta = asString(data.text) ?? ''
        if (delta) store().appendDelta(sessionId, delta)
        break
      }
      case 'assistant_done': {
        const text = asString(data.text)
        if (typeof text === 'string') store().setLiveText(sessionId, text)
        break
      }
      case 'assistant_interrupted': {
        const text = asString(data.text)
        if (typeof text === 'string') store().setLiveText(sessionId, text)
        store().finishLive(sessionId, 'interrupted')
        invalidateSession(sessionId)
        invalidateMessages(`direct:${sessionId}`)
        break
      }
      case 'tool_call':
      case 'tool_result': {
        const tool = asJson(data.tool_call)
        if (!tool) break
        const liveTool: LiveTool = {
          callId: asString(tool.call_id) ?? '',
          name: asString(tool.tool_name) ?? 'tool',
          args: asJson(tool.args) ?? {},
          status: normalizeToolStatus(asString(tool.status)),
          resultText: asString(tool.result_text) ?? null,
          error: asString(tool.error) ?? null,
          durationMs: typeof tool.duration_ms === 'number' ? tool.duration_ms : null,
          stdout: asString(tool.stdout) ?? null,
        }
        if (liveTool.callId) store().upsertLiveTool(sessionId, liveTool)
        invalidate(qk.events(sessionId), 150)
        break
      }
      case 'turn_finished': {
        const status = asString(data.status) ?? 'completed'
        store().finishLive(sessionId, status)
        if (selected !== sessionId && status !== 'cancelled') store().markUnread(sessionId)
        invalidateSession(sessionId)
        invalidateMessages(`direct:${sessionId}`)
        invalidateMessages(asString(data.conversation_id))
        invalidate(qk.toolCalls(sessionId), 300)
        invalidate(qk.events(sessionId), 400)
        invalidate(['tasks'], 300)
        break
      }
      case 'turn_error': {
        const error = buildTurnError(data, sessionId)
        store().setError(sessionId, error)
        store().finishLive(sessionId, 'failed')
        if (selected !== sessionId) store().markUnread(sessionId)
        invalidateSession(sessionId)
        invalidateMessages(`direct:${sessionId}`)
        break
      }
      case 'session_status': {
        const status = asString(data.status) ?? 'idle'
        useAppStore.setState((state) => ({
          sessions: state.sessions.map((session) =>
            session.id === sessionId ? { ...session, status } : session,
          ),
        }))
        invalidate(['sessions'], 300)
        break
      }
      default:
        break
    }
  }

  function dispatch(event: RuntimeEvent) {
    if (event.type && event.type !== 'event') return
    const kind = event.kind
    if (!kind) return
    const data = asJson(event.data) ?? {}
    const sessionId = event.session_id ?? asString(data.session_id)

    useEventsStore.getState().pushEvent(event)

    if (kind.startsWith('message.')) {
      handleMessageEvent(kind, data, sessionId)
      return
    }
    if (kind === 'group' || kind.startsWith('group.')) {
      handleGroupEvent(data)
      if (kind === 'group.round_completed') {
        invalidate(['tasks'], 200)
      }
      if (kind === 'group.task_completed') {
        invalidate(['tasks'], 200)
        invalidate(qk.recovery, 300)
      }
      return
    }

    switch (kind) {
      case 'turn_started':
      case 'assistant_delta':
      case 'assistant_done':
      case 'assistant_interrupted':
      case 'tool_call':
      case 'tool_result':
      case 'turn_finished':
      case 'turn_error':
      case 'session_status': {
        if (!sessionId) return
        handleTurnEvent(kind, data, sessionId)
        return
      }
      case 'session_created':
      case 'session_updated':
      case 'session_archived':
      case 'session_deleted':
      case 'session_restored': {
        invalidate(['sessions'], 80)
        if (sessionId) {
          invalidate(qk.session(sessionId), 100)
          if (sessionId === store().selectedSessionId) invalidate(qk.context(sessionId), 150)
        }
        return
      }
      case 'session_workspace_changed': {
        invalidate(['sessions'], 80)
        if (sessionId) invalidate(qk.session(sessionId), 100)
        return
      }
      case 'workspace_required': {
        if (sessionId) store().setWorkspacePrompt(sessionId)
        return
      }
      case 'canvas.opened':
      case 'canvas.updated':
      case 'canvas.view.updated': {
        // 规格 §10：只失效对应会话的画布查询；canvas.opened 且 open_intent=true
        // 且是当前会话时才切页签/选中文档（后台会话完成不弹其它会话的画布）。
        if (!sessionId) return
        invalidate(['canvas', sessionId], 120)
        if (kind === 'canvas.opened' && data.open_intent === true && sessionId === store().selectedSessionId) {
          const canvasId = asString(data.canvas_id)
          if (canvasId) {
            // 缺陷 6：canvas.opened 强制显示右侧容器（inspectorVisible=false 时也显示）
            useCanvasStore.getState().canvasForcedBySession[sessionId] = true
            useCanvasStore.setState({
              canvasForcedBySession: { ...useCanvasStore.getState().canvasForcedBySession, [sessionId]: true },
            })
            useCanvasStore.getState().setTab(sessionId, 'canvas')
            useCanvasStore.getState().setActiveCanvas(sessionId, canvasId)
            useCanvasStore.getState().markOpened(canvasId, false)
          }
        }
        return
      }
      case 'canvas.deleted': {
        if (!sessionId) return
        const canvasId = asString(data.canvas_id)
        if (canvasId && canvasId === useCanvasStore.getState().activeCanvasBySession[sessionId]) {
          useCanvasStore.getState().setActiveCanvas(sessionId, null)
        }
        invalidate(['canvas', sessionId], 120)
        return
      }
      case 'codegraph.index.started':
      case 'codegraph.index.progress':
      case 'codegraph.index.finished': {
        if (!sessionId) return
        invalidate(['canvas', sessionId, 'index'], 120)
        invalidate(['canvas', sessionId, 'documents'], 300)
        return
      }
      case 'task': {
        invalidate(['tasks'], 120)
        const taskId = asString(data.task_id) ?? asString(data.id)
        if (taskId) {
          invalidate(qk.task(taskId), 200)
          invalidate(qk.taskBudget(taskId), 200)
          invalidate(qk.taskUsage(taskId), 300)
        }
        invalidate(qk.recovery, 300)
        return
      }
      case 'budget_blocked':
      case 'budget_event': {
        const taskId = asString(data.task_id)
        if (taskId) {
          invalidate(qk.taskBudget(taskId), 100)
          invalidate(qk.taskBudgetEvents(taskId), 150)
        }
        invalidate(['tasks'], 150)
        return
      }
      case 'execution.checkpoint.created':
      case 'execution.paused_budget':
      case 'execution.recovering':
      case 'execution.resumed': {
        const taskId = asString(data.task_id)
        if (taskId) {
          invalidate(['execution-control', taskId], 100)
          invalidate(['checkpoints', taskId], 100)
          invalidate(['tasks'], 150)
        }
        return
      }
      case 'budget.warning':
      case 'budget.exhausted':
      case 'budget.grant_approved':
      case 'budget.grant_rejected': {
        const taskId = asString(data.task_id)
        if (taskId) {
          invalidate(['execution-control', taskId], 100)
          invalidate(['budget-requests', taskId], 100)
          invalidate(['tasks'], 150)
        }
        return
      }
      case 'progress.updated':
      case 'progress.stalled':
      case 'progress.advanced': {
        const taskId = asString(data.task_id)
        if (taskId) invalidate(['execution-control', taskId], 100)
        return
      }
      case 'group.round_advanced':
      case 'group.round_completed':
      case 'group.task_completed': {
        const groupId = asString(data.group_id)
        if (groupId) {
          invalidate(qk.groups, 100)
          invalidate(['group-sessions', groupId], 100)
        }
        return
      }
      case 'supervisor.budget_request.created': {
        const taskId = asString(data.task_id)
        if (taskId) invalidate(['budget-requests', taskId], 100)
        return
      }
      case 'collaboration': {
        invalidate(qk.collaborations, 120)
        const collabId = asString(data.collaboration_id) ?? asString(data.id)
        if (collabId) invalidate(qk.edges(collabId), 150)
        if (sessionId) invalidate(qk.sessionCollaborations(sessionId), 200)
        return
      }
      case 'subscription':
      case 'subscription_blocked': {
        if (sessionId) {
          invalidate(qk.subscriptions(sessionId), 150)
          invalidate(qk.inbox(sessionId), 150)
        }
        return
      }
      case 'verification':
      case 'verification_pending':
      case 'verification_resolved': {
        invalidate(qk.verifications, 120)
        return
      }
      case 'delivery': {
        const messageId = asString(data.message_id)
        if (messageId) invalidate(qk.messages(asString(data.conversation_id) ?? ''), 100)
        invalidate(qk.recovery, 300)
        return
      }
      case 'supervisor':
      case 'supervisor_alert': {
        invalidate(qk.supervisors, 150)
        invalidate(qk.alerts(), 150)
        const level = (asString(data.level) ?? asString(data.severity) ?? '').toLowerCase()
        if (level === 'critical' || level === 'error') {
          store().pushToast({
            kind: 'warning',
            title: '监督告警',
            detail: asString(data.message) ?? undefined,
          })
        }
        return
      }
      case 'harness_index_started':
      case 'harness_index_progress':
      case 'harness_index_completed':
      case 'harness_index_failed': {
        if (!sessionId) return
        const current = store().indexStates[sessionId] ?? {}
        const phase =
          kind === 'harness_index_started'
            ? 'building'
            : kind === 'harness_index_completed'
              ? 'ready'
              : kind === 'harness_index_failed'
                ? 'failed'
                : 'building'
        store().setIndexState(sessionId, {
          ...current,
          ...data,
          phase,
          building: phase === 'building',
          updatedAt: Date.now(),
        })
        if (phase !== 'building') invalidate(qk.index(sessionId), 150)
        if (phase === 'failed') {
          store().pushToast({
            kind: 'warning',
            title: '代码索引失败',
            detail: asString(data.error) ?? '旧索引仍可用',
          })
        }
        return
      }
      case 'harness_file_read_advice': {
        if (sessionId) store().pushReadAdvice(sessionId, data)
        return
      }
      case 'agent_created':
      case 'agent_updated':
      case 'agent_archived':
      case 'agent_deleted': {
        invalidate(qk.agents(false), 100)
        invalidate(qk.agents(true), 100)
        return
      }
      case 'model_created':
      case 'model_updated':
      case 'model_deleted': {
        invalidate(qk.models(false), 100)
        invalidate(qk.models(true), 100)
        return
      }
      case 'error':
      case 'runtime': {
        if (sessionId && sessionId === store().selectedSessionId) {
          invalidate(qk.errors(sessionId), 200)
        }
        return
      }
      default:
        return
    }
  }

  function invalidateAll() {
    queryClient.invalidateQueries()
  }

  return { dispatch, invalidateAll }
}

function buildTurnError(data: Json, sessionId: string): TurnError {
  const nested = asJson(data.error)
  const source = nested ?? data
  return {
    turn_id: asString(data.turn_id) ?? asString(source.turn_id) ?? undefined,
    session_id: sessionId,
    code: asString(source.code) ?? asString(source.error_code) ?? 'turn_failed',
    message:
      asString(source.message) ??
      asString(source.error) ??
      asString(source.detail) ??
      '轮次失败，未返回错误详情',
    category: asString(source.category) ?? undefined,
    trace_id: asString(source.trace_id) ?? asString(data.trace_id) ?? undefined,
    created_at: new Date().toISOString(),
  }
}

function normalizeToolStatus(status: string | null): string {
  if (!status) return 'running'
  switch (status) {
    case 'pending':
    case 'claimed':
    case 'started':
    case 'running':
      return 'running'
    case 'success':
    case 'succeeded':
    case 'completed':
      return 'completed'
    case 'failed':
    case 'error':
      return 'failed'
    case 'denied':
      return 'denied'
    case 'cancelled':
      return 'cancelled'
    default:
      return status
  }
}

function asString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function asJson(value: unknown): Json | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as Json
  return null
}

/** Conversation id for a direct session timeline. */
export function directConversationId(sessionId: string): string {
  return `direct:${sessionId}`
}

export function conversationIdOf(message: UnifiedMessage): string {
  return message.conversation_id
}
