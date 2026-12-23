import { describe, expect, it } from 'vitest'
import type { Group, GroupMember, GroupMessage } from '../../api/types'
import {
  canPause,
  canResume,
  canSpeak,
  canStop,
  DEFAULT_GROUP_HANDOFF,
  dispatchableMembers,
  dividerTone,
  groupStatusTone,
  groupMemberActivities,
  intentAskOf,
  intentSignalTone,
  isDivider,
  memberName,
  memberThinkingEnabled,
  messageAuthor,
  normalizeMemberIntent,
  openIntentSignals,
  orderedMembers,
  roundLabel,
  serializeMemberIntent,
  speakerMembers,
  userMember,
  validateMemberIntent,
  verdictTone,
  unwrapCreatedGroup,
} from './group-utils'

const member = (sessionId: string, role: string, order: number, name = sessionId): GroupMember => ({
  session_id: sessionId,
  role,
  speak_order: order,
  name,
})

const group = (status: string, members: GroupMember[]): Group => ({
  id: 'g1',
  name: 'Relay',
  status,
  members,
})

const message = (kind: string, content = ''): GroupMessage => ({
  id: `m-${kind}`,
  kind,
  content,
})

describe('group status gating', () => {
  it('defaults new groups to conversational message handoff', () => {
    expect(DEFAULT_GROUP_HANDOFF).toBe('message')
  })

  it('maps statuses to badge tones', () => {
    expect(groupStatusTone('active')).toBe('accent')
    expect(groupStatusTone('paused')).toBe('warning')
    expect(groupStatusTone('ended')).toBe('success')
    expect(groupStatusTone('stopped')).toBe('danger')
    expect(groupStatusTone('archived')).toBe('neutral')
    expect(groupStatusTone(undefined)).toBe('neutral')
    expect(verdictTone('accepted')).toBe('success')
    expect(verdictTone('rejected')).toBe('danger')
    expect(verdictTone(null)).toBe('outline')
  })

  it('only allows speech on active groups and pause/resume symmetrically', () => {
    expect(canSpeak({ status: 'active' } as Group)).toBe(true)
    expect(canSpeak({ status: 'paused' } as Group)).toBe(false)
    expect(canPause({ status: 'active' } as Group)).toBe(true)
    expect(canPause({ status: 'paused' } as Group)).toBe(false)
    expect(canResume({ status: 'paused' } as Group)).toBe(true)
    expect(canResume({ status: 'active' } as Group)).toBe(false)
    expect(canStop({ status: 'paused' } as Group)).toBe(true)
    expect(canStop({ status: 'ended' } as Group)).toBe(false)
  })
})

describe('group member ordering', () => {
  const g = group('active', [
    member('b', 'speaker', 2, 'B'),
    member('u', 'user', 0, 'User'),
    member('a', 'speaker', 1, 'A'),
  ])

  it('sorts by speak_order and separates the user seat from speakers', () => {
    expect(orderedMembers(g).map((m) => m.session_id)).toEqual(['u', 'a', 'b'])
    expect(speakerMembers(g).map((m) => m.name)).toEqual(['A', 'B'])
    expect(userMember(g)?.session_id).toBe('u')
    expect(orderedMembers(null)).toEqual([])
  })

  it('keeps pure Chat reviewers out of manually dispatchable speakers', () => {
    const reviewer = { ...member('a', 'speaker', 1, 'Reviewer A'), execution_mode: 'chat_reviewer' as const, reviewer_slot: 'reviewer_a' as const }
    const worker = { ...member('b', 'speaker', 2, 'Worker') }
    const reviewerGroup = group('active', [reviewer, worker])
    expect(speakerMembers(reviewerGroup).map((m) => m.session_id)).toEqual(['a', 'b'])
    expect(dispatchableMembers(reviewerGroup).map((m) => m.session_id)).toEqual(['b'])
  })

  it('resolves author names with explicit fallbacks', () => {
    const members = orderedMembers(g)
    expect(memberName('a', members)).toBe('A')
    expect(memberName('missing', members, 'fallback')).toBe('fallback')
    expect(memberName(null, members)).toBe('—')
    const userMessage: GroupMessage = { id: '1', content: 'hi', role: 'user', session_id: 'u' }
    expect(messageAuthor(userMessage, members, 'User fallback')).toBe('User')
    const agentMessage: GroupMessage = { id: '2', content: 'ok', role: 'agent', session_id: 'ghost', sender: 'S' }
    expect(messageAuthor(agentMessage, members, 'User')).toBe('S')
  })

  it('orders speaking then waiting members and keeps the rest online', () => {
    const members = [
      { ...member('a', 'speaker', 0, 'A'), status: 'running', connection_state: 'connected' },
      { ...member('b', 'speaker', 1, 'B'), status: 'idle', connection_state: 'connected' },
      { ...member('c', 'speaker', 2, 'C'), status: 'idle', connection_state: 'connected' },
    ]
    const entries = groupMemberActivities(members, 'a', 'b', 'active')
    expect(entries.map((entry) => [entry.member.session_id, entry.activity])).toEqual([
      ['a', 'speaking'],
      ['b', 'waiting'],
      ['c', 'online'],
    ])
  })

  it('shows true offline state and clears speaking states after pause', () => {
    const members = [
      { ...member('a', 'speaker', 0), status: 'running', connection_state: 'connected' },
      { ...member('b', 'speaker', 1), status: 'idle', connection_state: 'disconnected' },
    ]
    const entries = groupMemberActivities(members, 'a', 'b', 'paused')
    expect(entries.map((entry) => [entry.member.session_id, entry.activity])).toEqual([
      ['a', 'online'],
      ['b', 'offline'],
    ])
  })

  it('derives the waiting member when the REST snapshot still points at the live speaker', () => {
    const members = [
      { ...member('a', 'speaker', 0), status: 'running' },
      { ...member('b', 'speaker', 1), status: 'idle' },
      { ...member('c', 'speaker', 2), status: 'idle' },
    ]
    const entries = groupMemberActivities(members, 'a', 'a', 'active')
    expect(entries.map((entry) => [entry.member.session_id, entry.activity])).toEqual([
      ['a', 'speaking'],
      ['b', 'waiting'],
      ['c', 'online'],
    ])
  })
})

describe('group timeline dividers', () => {
  it('treats round/verdict/retry as dividers only', () => {
    expect(isDivider(message('round'))).toBe(true)
    expect(isDivider(message('verdict'))).toBe(true)
    expect(isDivider(message('retry'))).toBe(true)
    expect(isDivider(message('group'))).toBe(false)
  })

  it('tones verdicts from real backend content', () => {
    expect(dividerTone(message('verdict', '验收通过：完成'))).toBe('success')
    expect(dividerTone(message('verdict', '验收驳回：继续'))).toBe('danger')
    expect(dividerTone(message('verdict', 'Verdict accepted: ok'))).toBe('success')
    expect(dividerTone(message('verdict', 'plain'))).toBe('default')
    expect(dividerTone(message('retry'))).toBe('warning')
    expect(dividerTone(message('round'))).toBe('default')
  })

  it('formats rounds with and without a max', () => {
    expect(roundLabel({ round_no: 3, max_rounds: 0 }, 'Round {round}', 'Round {round}/{max}')).toBe('Round 3')
    expect(roundLabel({ round_no: 3, max_rounds: 5 }, 'Round {round}', 'Round {round}/{max}')).toBe('Round 3/5')
  })
})

describe('structured intent helpers', () => {
  it('normalizes legacy strings into goal', () => {
    expect(normalizeMemberIntent('负责代码审查')).toEqual({
      role: '',
      goal: '负责代码审查',
      scope: '',
      done_criteria: '',
      handoff_rule: '',
      text: '',
      thinking: 'off',
    })
    expect(normalizeMemberIntent(undefined).goal).toBe('')
    const parsed = normalizeMemberIntent({
      role: '审查者', goal: '审查实现', scope: '只读', done_criteria: '列缺陷', handoff_rule: '交给实现者',
    })
    expect(parsed.role).toBe('审查者')
    expect(parsed.done_criteria).toBe('列缺陷')
    expect(parsed.handoff_rule).toBe('交给实现者')
  })

  it('keeps thinking high through normalize/serialize/validate and legacy off unchanged', () => {
    const high = normalizeMemberIntent({
      goal: '审查实现', done_criteria: '列缺陷', thinking: 'high',
    })
    expect(high.thinking).toBe('high')
    expect(validateMemberIntent(high)).toBeNull()
    expect(serializeMemberIntent(high)).toMatchObject({ thinking: 'high' })
    expect(serializeMemberIntent(normalizeMemberIntent('只写目标'))).toBe('只写目标')
    expect(memberThinkingEnabled({
      session_id: 's1', role: 'speaker', speak_order: 0, name: 'A',
      member_intent: { goal: 'g', done_criteria: 'd', thinking: 'high' },
    })).toBe(true)
    expect(memberThinkingEnabled({
      session_id: 's2', role: 'speaker', speak_order: 1, name: 'B',
      member_intent: { goal: 'g', done_criteria: 'd' },
    })).toBe(false)
    // thinking=high alone is structured: goal is still required.
    expect(validateMemberIntent(normalizeMemberIntent({ thinking: 'high' }))).toBe('goal')
  })

  it('serializes goal-only intents as legacy strings and structured ones as objects', () => {
    expect(serializeMemberIntent(normalizeMemberIntent('只写目标'))).toBe('只写目标')
    expect(serializeMemberIntent(normalizeMemberIntent(''))).toBeNull()
    const out = serializeMemberIntent(normalizeMemberIntent({
      goal: '审查实现', done_criteria: '列缺陷',
    }))
    expect(out).toMatchObject({ goal: '审查实现', done_criteria: '列缺陷', scope: '', handoff_rule: '', role: '' })
    expect(typeof out).toBe('object')
  })

  it('reads intent_ask metadata and filters open signals', () => {
    const msg: GroupMessage = {
      id: 'm-ask', kind: 'group', content: '输出',
      metadata: { intent_ask: { from: 'A', target: 'B', ask: '审查', expected_action: '交接', done_criteria: '列缺陷', intent_ref: 'intent:abc' } },
    }
    expect(intentAskOf(msg)?.ask).toBe('审查')
    expect(intentAskOf(message('group'))).toBeNull()
    const signals = [
      { id: 's1', session_id: 's_a', kind: 'blocked', status: 'open' },
      { id: 's2', session_id: 's_b', kind: 'handoff' },
      { id: 's3', session_id: 's_a', kind: 'need_info', status: 'resolved' },
    ]
    expect(openIntentSignals(signals).map((s) => s.id)).toEqual(['s1', 's2'])
    expect(intentSignalTone('blocked')).toBe('danger')
    expect(intentSignalTone('need_info')).toBe('warning')
    expect(intentSignalTone('handoff')).toBe('info')
  })

  it('renders intent signals as dividers with kind-aware tone', () => {
    const blocked = message('intent', '成员 A 报告受阻（blocked）：缺文档')
    expect(isDivider(blocked)).toBe(true)
    expect(dividerTone(blocked)).toBe('danger')
    expect(dividerTone(message('intent', '成员 A 报告需要澄清（need_info）'))).toBe('warning')
  })
})

describe('structured member intent schema validation (P1)', () => {
  it('accepts empty intent and goal-only legacy string', () => {
    expect(validateMemberIntent(normalizeMemberIntent(''))).toBeNull()
    expect(validateMemberIntent(normalizeMemberIntent('负责修复缺陷'))).toBeNull()
  })

  it('requires goal and done_criteria for object-shaped intents', () => {
    expect(
      validateMemberIntent(normalizeMemberIntent({ done_criteria: '有测试通过' })),
    ).toBe('goal')
    expect(
      validateMemberIntent(
        normalizeMemberIntent({ goal: '修复缺陷', role: '修复者' }),
      ),
    ).toBe('done_criteria')
    expect(
      validateMemberIntent(
        normalizeMemberIntent({ role: '修复者', goal: '   ', done_criteria: '有测试通过' }),
      ),
    ).toBe('goal')
    expect(
      validateMemberIntent(
        normalizeMemberIntent({
          goal: '修复缺陷',
          done_criteria: '有测试通过',
          handoff_rule: '交给审查者',
        }),
      ),
    ).toBeNull()
  })
})


describe('unwrapCreatedGroup', () => {
  it('unwraps the V3 nested group response', () => {
    const group = { id: 'g1', name: '群组', status: 'active' } as Group
    expect(unwrapCreatedGroup({ group })).toBe(group)
  })

  it('accepts a flat Group response for backward compatibility', () => {
    const group = { id: 'g1', name: '群组', status: 'active' } as Group
    expect(unwrapCreatedGroup(group)).toBe(group)
  })
})
