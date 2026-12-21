import type { PlanItem, StageEvent, StageItem } from '../../api/types'

export function stageStatusTone(status: string): 'success' | 'warning' | 'danger' | 'accent' | 'neutral' {
  if (status === 'passed') return 'success'
  if (status === 'escalated' || status === 'rejected') return 'danger'
  if (status === 'awaiting_review' || status === 'reworking') return 'warning'
  if (status === 'unlocked' || status === 'in_progress') return 'accent'
  return 'neutral'
}

export function verificationDecisionTone(decision: string | undefined): 'success' | 'warning' | 'danger' | 'neutral' {
  if (decision === 'pass') return 'success'
  if (decision === 'rework') return 'warning'
  if (decision === 'reject') return 'danger'
  return 'neutral'
}

export function reviewReason(feedback: unknown): string {
  if (!feedback) return ''
  if (typeof feedback === 'string') return feedback
  if (typeof feedback === 'object') {
    const record = feedback as Record<string, unknown>
    return String(record.reason ?? record.expected_change ?? '')
  }
  return ''
}

export function eventTone(kind: string): 'success' | 'warning' | 'danger' | 'accent' | 'neutral' {
  if (kind === 'task.completed' || kind === 'stage.passed' || kind === 'artifact.pushed' || kind === 'gate.passed') return 'success'
  if (kind === 'stage.escalated' || kind === 'stage.rejected' || kind === 'artifact.push_failed' || kind === 'gate.blocked') return 'danger'
  if (kind === 'rework.requested' || kind === 'stage.awaiting_review_timeout' || kind === 'artifact.reverted') return 'warning'
  if (kind === 'review.decided' || kind === 'review.requested' || kind === 'artifact.submitted') return 'accent'
  return 'neutral'
}

export function eventDotTone(kind: string, event: StageEvent): string {
  if (kind === 'review.decided') {
    const decision = String((event.payload as Record<string, unknown> | undefined)?.decision ?? '')
    if (decision === 'pass') return 'bg-success'
    if (decision === 'reject') return 'bg-danger'
    return 'bg-warning'
  }
  if (kind === 'task.completed' || kind === 'stage.passed' || kind === 'artifact.pushed' || kind === 'gate.passed') return 'bg-success'
  if (kind === 'stage.escalated' || kind === 'stage.rejected' || kind === 'artifact.push_failed' || kind === 'gate.blocked') return 'bg-danger'
  if (kind === 'rework.requested' || kind === 'artifact.reverted') return 'bg-warning'
  return 'bg-fg-subtle'
}

export function eventSummary(event: StageEvent): string {
  const payload = (event.payload ?? {}) as Record<string, unknown>
  const stageId = typeof payload.stage_id === 'string' ? payload.stage_id : ''
  switch (event.kind) {
    case 'stage.planned':
      return `${Array.isArray(payload.stages) ? payload.stages.length : 0} stages planned`
    case 'artifact.submitted':
      return `${stageId} · ${String(payload.ref ?? '')}${payload.summary ? ` · ${String(payload.summary)}` : ''}`
    case 'review.decided':
      return `${stageId} · ${String(payload.decision ?? '')} · rev ${String(payload.revision ?? '')}${reviewReason(payload.feedback) ? ` · ${reviewReason(payload.feedback)}` : ''}`
    case 'rework.requested':
      return `${stageId} · attempt ${String(payload.attempt ?? '')}${reviewReason(payload.feedback) ? ` · ${reviewReason(payload.feedback)}` : ''}`
    case 'stage.escalated':
      return `${stageId} · ${String(payload.reason ?? '')}`
    case 'stage.rolled_back':
      return `${String(payload.rejected_stage_id ?? stageId)} → ${String(payload.rollback_to_stage_id ?? '')}`
    case 'task.completed':
      return `${event.revision ? `rev ${event.revision} · ` : ''}all stages passed`
    case 'artifact.pushed':
      return `${stageId} · ${String(payload.mode ?? 'remote')} · ${String(payload.commit ?? '')} → ${String(payload.remote_ref ?? '')}`
    case 'artifact.push_failed': {
      const reasons = Array.isArray(payload.reasons) ? payload.reasons.map(String) : []
      return `${stageId} · push 未通过${reasons.length ? ` · ${reasons.join('; ')}` : ''}`
    }
    case 'artifact.reverted':
      return `${stageId} · revert ${String(payload.reverted_commit ?? '')} → ${String(payload.revert_commit ?? '')}${payload.reason ? ` · ${String(payload.reason)}` : ''}`
    case 'gate.passed':
      return `push gate 通过 · ${String(payload.commit ?? '')}${payload.auto_push_on_pass ? ' · 自动 push 已开启' : ' · 自动 push 未开启'}`
    case 'gate.blocked': {
      const codes = Array.isArray(payload.reason_codes) ? payload.reason_codes.map(String) : []
      const reasons = Array.isArray(payload.reasons) ? payload.reasons.map(String) : []
      return `push gate 阻塞 · ${String(payload.commit ?? '')}${codes.length ? ` · ${codes.join(', ')}` : ''}${reasons.length && !codes.length ? ` · ${reasons.join('; ')}` : ''}`
    }
    default:
      return stageId || (typeof payload.reason === 'string' ? payload.reason : '')
  }
}

export function buildBaselinePayload(items: { id?: string; title: string; criteria: string }[]): {
  items: { id?: string; title: string; criteria: string }[]
} {
  return {
    items: items
      .map((row) => ({ ...(row.id ? { id: row.id } : {}), title: row.title.trim(), criteria: row.criteria.trim() }))
      .filter((row) => row.title),
  }
}

export function buildDecisionPayload(
  stage: StageItem,
  decision: 'pass' | 'rework' | 'reject',
  reason: string,
  rollbackTo: string,
  replan: boolean,
): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    revision: stage.current_revision ?? 1,
    decision,
    feedback: { reason: reason.trim() },
  }
  if (decision === 'reject') {
    payload.rollback_to_stage_id = rollbackTo || null
    payload.replan = replan
  }
  return payload
}

export function splitMergedPlan(plan: { items: PlanItem[]; proposals: PlanItem[]; superseded: PlanItem[] }): {
  active: PlanItem[]
  proposals: PlanItem[]
  superseded: PlanItem[]
} {
  return {
    active: [...plan.items].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0)),
    proposals: plan.proposals,
    superseded: plan.superseded,
  }
}