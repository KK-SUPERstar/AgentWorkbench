import { QueryClient } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createEventDispatcher } from './dispatcher'
import { useAppStore } from '../stores/app'
import { useEventsStore } from '../stores/events'
import type { RuntimeEvent } from '../api/types'

function event(kind: string, sessionId: string | null, data: Record<string, unknown> = {}): RuntimeEvent {
  return { type: 'event', kind, session_id: sessionId, data, event_id: `${kind}-${Date.now()}-${Math.random()}` }
}

describe('event dispatcher', () => {
  const queryClient = new QueryClient()
  const dispatcher = createEventDispatcher({ queryClient })

  beforeEach(() => {
    useAppStore.setState({
      sessions: [
        {
          id: 's1',
          name: 'one',
          status: 'idle',
          adapter_type: 'api',
        },
        {
          id: 's2',
          name: 'two',
          status: 'idle',
          adapter_type: 'api',
        },
      ],
      selectedSessionId: 's1',
      live: {},
      unread: {},
      errors: {},
      indexStates: {},
      readAdvice: {},
    })
    useEventsStore.setState({ notices: {} })
  })

  it('resets and accumulates streaming text', () => {
    dispatcher.dispatch(event('turn_started', 's1', { turn_id: 't1' }))
    dispatcher.dispatch(event('assistant_delta', 's1', { text: 'hello ' }))
    dispatcher.dispatch(event('assistant_delta', 's1', { text: 'world' }))
    const live = useAppStore.getState().live.s1
    expect(live.turnId).toBe('t1')
    expect(live.text).toBe('hello world')
    expect(live.running).toBe(true)
  })

  it('uses assistant_done as authoritative final text', () => {
    dispatcher.dispatch(event('turn_started', 's1', {}))
    dispatcher.dispatch(event('assistant_delta', 's1', { text: 'partial' }))
    dispatcher.dispatch(event('assistant_done', 's1', { text: 'final answer' }))
    expect(useAppStore.getState().live.s1.text).toBe('final answer')
  })

  it('upserts tool calls by call id and merges results', () => {
    dispatcher.dispatch(
      event('tool_call', 's1', {
        tool_call: { call_id: 'c1', tool_name: 'read_file', status: 'running', args: { path: 'a' } },
      }),
    )
    dispatcher.dispatch(
      event('tool_result', 's1', {
        tool_call: {
          call_id: 'c1',
          tool_name: 'read_file',
          status: 'success',
          result_text: 'ok',
          duration_ms: 12,
        },
      }),
    )
    const tools = useAppStore.getState().live.s1.tools
    expect(tools).toHaveLength(1)
    expect(tools[0].status).toBe('completed')
    expect(tools[0].resultText).toBe('ok')
  })

  it('marks unread when another session finishes', () => {
    dispatcher.dispatch(event('turn_started', 's2', { turn_id: 't2' }))
    dispatcher.dispatch(event('turn_finished', 's2', { status: 'completed' }))
    expect(useAppStore.getState().unread.s2).toBe(1)
    expect(useAppStore.getState().live.s2.running).toBe(false)
  })

  it('does not mark the selected session unread', () => {
    dispatcher.dispatch(event('turn_finished', 's1', { status: 'completed' }))
    expect(useAppStore.getState().unread.s1 ?? 0).toBe(0)
  })

  it('records turn errors with trace id', () => {
    dispatcher.dispatch(
      event('turn_error', 's1', {
        turn_id: 't9',
        error: { code: 'model_timeout', message: 'timeout', trace_id: 'tr_1' },
      }),
    )
    const error = useAppStore.getState().errors.s1
    expect(error?.code).toBe('model_timeout')
    expect(error?.trace_id).toBe('tr_1')
  })

  it('dedupes read advice by path/version/turn', () => {
    const advice = { path: 'a.ts', first_line: 1, last_line: 10, version: 2, turn_id: 't1', repeat: true }
    dispatcher.dispatch(event('harness_file_read_advice', 's1', advice))
    dispatcher.dispatch(event('harness_file_read_advice', 's1', advice))
    expect(useAppStore.getState().readAdvice.s1).toHaveLength(1)
  })

  it('merges harness index progress into session state', () => {
    dispatcher.dispatch(event('harness_index_progress', 's1', { scanned: 10, total: 20 }))
    dispatcher.dispatch(event('harness_index_completed', 's1', { files: 20, symbols: 100 }))
    const state = useAppStore.getState().indexStates.s1
    expect(state.phase).toBe('ready')
    expect(state.files).toBe(20)
  })

  it('does not duplicate persisted group verdict as a live notice', () => {
    dispatcher.dispatch(
      event('group', null, {
        group_id: 'g1',
        status: 'verdict',
        accepted: true,
        reason: 'done',
      }),
    )
    expect(useEventsStore.getState().notices.g1 ?? []).toHaveLength(0)
  })

  it('surfaces context_limit_blocked with recovery guidance', () => {
    dispatcher.dispatch(
      event('context_manager', 's1', {
        status: 'context_limit_blocked',
        warnings: ['force_failed'],
        block_cooldown_seconds: 60,
      }),
    )
    const toast = useAppStore.getState().toasts.find((item) => item.title === '上下文保护已阻断本轮')
    expect(toast?.kind).toBe('error')
    expect(toast?.detail).toContain('本轮未调用模型')
    expect(toast?.detail).toContain('keep_messages')
    expect(toast?.detail).toContain('60 秒冷却期')
    expect(toast?.detail).toContain('暂停自动压缩')
    expect(toast?.detail).toContain('force_failed')
  })

  it('invalidates task plan/stage queries and warns on stage escalation', () => {
    vi.useFakeTimers()
    try {
      const spy = vi.spyOn(queryClient, 'invalidateQueries')
      dispatcher.dispatch(event('stage.escalated', 's1', { task_id: 't1', stage_id: 'st1', reason: 'max_rework' }))
      vi.advanceTimersByTime(300)
      const keys = spy.mock.calls.map((call) => JSON.stringify((call[0] as { queryKey?: unknown })?.queryKey))
      expect(keys).toContain(JSON.stringify(['task-plan', 't1']))
      expect(keys).toContain(JSON.stringify(['task-stages', 't1']))
      expect(useAppStore.getState().toasts.some((toast) => toast.title === '阶段升级，需人工处理')).toBe(true)
      spy.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })

  it('invalidates task plan and stage queries on plan/stage events', () => {
    vi.useFakeTimers()
    try {
      const spy = vi.spyOn(queryClient, 'invalidateQueries')
      dispatcher.dispatch(event('plan.proposal_decided', null, { task_id: 't2' }))
      dispatcher.dispatch(event('task.completed', null, { task_id: 't2' }))
      vi.advanceTimersByTime(300)
      const keys = spy.mock.calls.map((call) => JSON.stringify((call[0] as { queryKey?: unknown })?.queryKey))
      expect(keys).toContain(JSON.stringify(['task-plan', 't2']))
      expect(keys).toContain(JSON.stringify(['task-stages', 't2']))
      spy.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('subscription status invalidation', () => {
  it('refreshes subscription-status alongside subscriptions and inbox', () => {
    vi.useFakeTimers()
    try {
      const client = new QueryClient()
      const local = createEventDispatcher({ queryClient: client })
      const spy = vi.spyOn(client, 'invalidateQueries')
      local.dispatch(event('subscription_blocked', 's9', {}))
      vi.advanceTimersByTime(250)
      const keys = spy.mock.calls.map((call) => JSON.stringify((call[0] as { queryKey?: unknown })?.queryKey))
      expect(keys).toContain(JSON.stringify(['subscription-status', 's9']))
      expect(keys).toContain(JSON.stringify(['subscriptions', 's9']))
      expect(keys).toContain(JSON.stringify(['inbox', 's9']))
      spy.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })
})
