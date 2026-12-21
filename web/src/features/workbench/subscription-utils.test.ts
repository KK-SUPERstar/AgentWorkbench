import { describe, expect, it } from 'vitest'
import {
  buildSubscriptionPayload,
  formatSignalAge,
  inboxEntryPreview,
} from './subscription-utils'

describe('F-04 subscription utils', () => {
  it('builds payload with trimmed lists and omits empty optional fields', () => {
    expect(
      buildSubscriptionPayload({
        collaborationId: ' collab-1 ',
        triggerMode: 'wake',
        sources: ' s1, s2\n',
        eventKinds: 'task, delivery',
      }),
    ).toEqual({
      collaboration_id: 'collab-1',
      trigger_mode: 'wake',
      source_session_ids: ['s1', 's2'],
      event_kinds: ['task', 'delivery'],
    })
    expect(
      buildSubscriptionPayload({
        collaborationId: 'c1',
        triggerMode: 'observe',
        sources: ' ',
        eventKinds: '',
      }),
    ).toEqual({ collaboration_id: 'c1', trigger_mode: 'observe' })
  })

  it('rejects missing collaboration id', () => {
    expect(() =>
      buildSubscriptionPayload({
        collaborationId: '  ',
        triggerMode: 'observe',
        sources: '',
        eventKinds: '',
      }),
    ).toThrow(/collaboration_id/)
  })
})

describe('F-06 signal age formatting', () => {
  it('formats seconds/minutes/hours safely', () => {
    expect(formatSignalAge(null)).toBe('—')
    expect(formatSignalAge(42)).toBe('42s')
    expect(formatSignalAge(125)).toBe('2m5s')
    expect(formatSignalAge(7325)).toBe('2h2m')
  })

  it('builds inbox preview from kind/status', () => {
    expect(inboxEntryPreview({ kind: 'task', status: 'queued' })).toBe('task · queued')
    expect(inboxEntryPreview({ event_kind: 'delivery' })).toBe('delivery')
  })
})