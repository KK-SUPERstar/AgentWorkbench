import { describe, expect, it } from 'vitest'
import type { PlanItem, StageEvent, StageItem } from '../../api/types'
import {
  buildBaselinePayload,
  buildDecisionPayload,
  eventDotTone,
  eventSummary,
  eventTone,
  reviewReason,
  splitMergedPlan,
  stageStatusTone,
  verificationDecisionTone,
} from './task-planning-utils'

const stage = (overrides: Partial<StageItem> = {}): StageItem => ({
  stage_id: 'st1',
  title: 'st1',
  status: 'awaiting_review',
  current_revision: 2,
  ...overrides,
})

describe('task planning utils', () => {
  it('sorts merged plan items by seq and keeps proposals/superseded separate', () => {
    const items: PlanItem[] = [
      { id: 'b', title: 'B', seq: 2, source: 'agent' },
      { id: 'a', title: 'A', seq: 1, source: 'human' },
    ]
    const proposals: PlanItem[] = [{ id: 'p', title: 'P', approval_status: 'pending_approval' }]
    const superseded: PlanItem[] = [{ id: 'old', title: 'Old', superseded_by: 'p' }]
    const merged = splitMergedPlan({ items, proposals, superseded })
    expect(merged.active.map((item) => item.id)).toEqual(['a', 'b'])
    expect(merged.proposals).toHaveLength(1)
    expect(merged.superseded[0].superseded_by).toBe('p')
  })

  it('cleans baseline drafts and drops blank rows', () => {
    const payload = buildBaselinePayload([
      { id: 'pi1', title: '  A  ', criteria: '  ok ' },
      { title: '   ', criteria: 'x' },
      { title: 'New', criteria: '' },
    ])
    expect(payload.items).toEqual([
      { id: 'pi1', title: 'A', criteria: 'ok' },
      { title: 'New', criteria: '' },
    ])
  })

  it('builds decision payloads with rollback/replan only for reject', () => {
    const pass = buildDecisionPayload(stage(), 'pass', 'good', 'st0', true)
    expect(pass).toEqual({ revision: 2, decision: 'pass', feedback: { reason: 'good' } })
    const rework = buildDecisionPayload(stage(), 'rework', 'fix', '', false)
    expect(rework).toEqual({ revision: 2, decision: 'rework', feedback: { reason: 'fix' } })
    const reject = buildDecisionPayload(stage(), 'reject', 'redo', 'st0', false)
    expect(reject).toEqual({
      revision: 2,
      decision: 'reject',
      feedback: { reason: 'redo' },
      rollback_to_stage_id: 'st0',
      replan: false,
    })
    expect(buildDecisionPayload(stage(), 'reject', '', '', true).rollback_to_stage_id).toBeNull()
  })

  it('maps stage/event tones and summaries', () => {
    expect(stageStatusTone('passed')).toBe('success')
    expect(stageStatusTone('escalated')).toBe('danger')
    expect(stageStatusTone('awaiting_review')).toBe('warning')
    expect(stageStatusTone('unlocked')).toBe('accent')
    expect(stageStatusTone('pending')).toBe('neutral')
    expect(verificationDecisionTone('pass')).toBe('success')
    expect(verificationDecisionTone('rework')).toBe('warning')
    expect(verificationDecisionTone('reject')).toBe('danger')
    expect(verificationDecisionTone(undefined)).toBe('neutral')
    expect(eventTone('task.completed')).toBe('success')
    expect(eventTone('rework.requested')).toBe('warning')
    expect(eventTone('review.decided')).toBe('accent')
    expect(reviewReason({ reason: 'missing test' })).toBe('missing test')
    expect(reviewReason({ expected_change: 'add rollback' })).toBe('add rollback')
    expect(reviewReason('plain')).toBe('plain')

    const decided: StageEvent = {
      kind: 'review.decided',
      payload: { stage_id: 'st1', decision: 'rework', revision: 2, feedback: { reason: 'fix' } },
    }
    expect(eventSummary(decided)).toContain('rework')
    expect(eventSummary(decided)).toContain('fix')
    expect(eventDotTone('review.decided', decided)).toBe('bg-warning')
    const passed: StageEvent = { kind: 'review.decided', payload: { decision: 'pass' } }
    expect(eventDotTone('review.decided', passed)).toBe('bg-success')
    expect(eventSummary({ kind: 'stage.planned', payload: { stages: [1, 2] } })).toBe('2 stages planned')
    expect(eventSummary({ kind: 'stage.rolled_back', payload: { rejected_stage_id: 'st2', rollback_to_stage_id: 'st1' } }))
      .toBe('st2 → st1')
    expect(eventSummary({ kind: 'task.completed', revision: 3, payload: {} })).toBe('rev 3 · all stages passed')
    expect(eventTone('gate.passed')).toBe('success')
    expect(eventTone('gate.blocked')).toBe('danger')
    expect(eventDotTone('gate.passed', { kind: 'gate.passed', payload: {} })).toBe('bg-success')
    expect(eventDotTone('gate.blocked', { kind: 'gate.blocked', payload: {} })).toBe('bg-danger')
    expect(eventSummary({ kind: 'gate.passed', payload: { commit: 'abc123', auto_push_on_pass: false } }))
      .toContain('自动 push 未开启')
    expect(eventSummary({ kind: 'gate.blocked', payload: { commit: 'abc123', reason_codes: ['verifier_actor_missing'] } }))
      .toContain('verifier_actor_missing')
  })
})