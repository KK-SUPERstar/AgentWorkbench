import type { PlanItem, StageItem } from '../../api/types'

export type GroupTaskStatus = 'passed' | 'active' | 'blocked' | 'pending'

export interface ParsedTaskItem {
  title: string
  criteria: string
}

export interface GroupTaskRow {
  key: string
  seq: number
  title: string
  criteria: string
  result: string
  status: GroupTaskStatus
  rawStageStatus?: string
  producerSessionId?: string | null
  reviewerSessionId?: string | null
  verifierSessionId?: string | null
}

const STATUS_WORD_RE = /^(?:已通过|通过|pass(?:ed)?|进行中|in[_ ]?progress|未执行|待执行|pending|阻塞|blocked|已完成|done|完成)$/i
const HEADER_WORD_RE = /^(?:序号|编号|#|任务(?:事项)?|事项|状态|执行(?:人)?|负责人|验收(?:标准)?|判据|结果|备注)$/i
const LIST_HEADING_RE = /^(?:任务清单|任务列表|待办事项|todo(?: list)?)[:：]?$/i

function cleanCell(value: string): string {
  return value.trim().replace(/^["'“”]+|["'“”]+$/g, '').trim()
}

/**
 * Parse a pasted task list into baseline items.
 * One task per line; supports numbered/bulleted lists and pipe/tab separated
 * title + criteria columns. Status words are intentionally not imported:
 * execution status is derived from stage events, never from pasted text.
 */
export function parseTaskList(text: string): ParsedTaskItem[] {
  const rows: ParsedTaskItem[] = []
  const seen = new Set<string>()
  const lines = text.replace(/\r\n?/g, '\n').split('\n')

  for (const raw of lines) {
    let line = raw.trim()
    if (!line) continue
    if (/^```/.test(line)) continue
    if (line.includes('|') && /^\|?[\s:|-]+\|?$/.test(line)) continue

    line = line
      .replace(/^(?:[-*•·]\s+|\d+\s*[.)、:：]\s*|\[\s*[xX✓]?\s*\]\s*)/, '')
      .trim()
    if (!line) continue

    let title = line
    let criteria = ''
    if (line.includes('|')) {
      const cells = line.replace(/^\|/, '').replace(/\|$/, '').split('|').map(cleanCell)
      if (cells.length > 1) {
        if (cells.every((cell) => !cell || HEADER_WORD_RE.test(cell))) continue
        title = cells[0]
        criteria = cells.slice(1).filter((cell) => cell && !STATUS_WORD_RE.test(cell)).join(' · ')
      }
    } else if (line.includes('\t')) {
      const cells = line.split('\t').map(cleanCell)
      if (cells.length > 1) {
        if (cells.every((cell) => !cell || HEADER_WORD_RE.test(cell))) continue
        title = cells[0]
        criteria = cells.slice(1).filter((cell) => cell && !STATUS_WORD_RE.test(cell)).join(' · ')
      }
    }

    title = cleanCell(title)
    if (!title || HEADER_WORD_RE.test(title) || LIST_HEADING_RE.test(title)) continue
    const key = title.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    rows.push({ title, criteria })
  }
  return rows
}

export function taskStatusFromStage(status?: string | null, itemStatus?: string | null): GroupTaskStatus {
  if (status) {
    if (status === 'passed') return 'passed'
    if (status === 'rejected' || status === 'escalated' || status === 'rolled_back') return 'blocked'
    if (status === 'unlocked' || status === 'in_progress' || status === 'reworking' || status === 'awaiting_review' || status === 'awaiting_verification') {
      return 'active'
    }
    if (status === 'pending') return 'pending'
  }
  if (itemStatus === 'done') return 'passed'
  if (itemStatus === 'blocked') return 'blocked'
  if (itemStatus === 'in_progress' || itemStatus === 'awaiting_review' || itemStatus === 'needs_rework') {
    return 'active'
  }
  return 'pending'
}

function stageResult(stage: StageItem | undefined, item: PlanItem | undefined): string {
  const report = (stage?.verification_reports ?? []).slice(-1)[0]
  if (report?.summary) return report.summary
  if (report?.checks?.length) {
    const failed = report.checks.find((check) => check.exit_code != null && check.exit_code !== 0)
    if (failed?.summary) return failed.summary
  }
  const review = (stage?.reviews ?? []).slice(-1)[0]
  if (review?.feedback) {
    if (typeof review.feedback === 'string') return review.feedback
    const record = review.feedback as Record<string, unknown>
    const reason = record.reason ?? record.expected_change
    if (reason) return String(reason)
  }
  if (item?.criteria) return item.criteria
  if (stage?.exit_criteria?.length) return stage.exit_criteria.join('；')
  return ''
}

/** Merge baseline items with the event-sourced stage projection into table rows. */
export function buildGroupTaskRows(items: PlanItem[], stages: StageItem[]): GroupTaskRow[] {
  const sortedItems = [...items].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
  const sortedStages = [...stages].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
  const byItemId = new Map<string, StageItem>()
  const byTitle = new Map<string, StageItem>()
  for (const stage of sortedStages) {
    if (stage.plan_item_id && !byItemId.has(stage.plan_item_id)) byItemId.set(stage.plan_item_id, stage)
    const titleKey = (stage.title ?? '').trim().toLowerCase()
    if (titleKey && !byTitle.has(titleKey)) byTitle.set(titleKey, stage)
  }

  const rows = sortedItems.map((item, index) => {
    const stage = byItemId.get(item.id)
      ?? byTitle.get(item.title.trim().toLowerCase())
      ?? (!sortedStages[index]?.plan_item_id ? sortedStages[index] : undefined)
    const status = taskStatusFromStage(stage?.status, item.status)
    return {
      key: item.id,
      seq: item.seq ?? index + 1,
      title: item.title,
      criteria: item.criteria ?? '',
      result: stageResult(stage, item),
      status,
      rawStageStatus: stage?.status,
      producerSessionId: stage?.producer_session_id ?? null,
      reviewerSessionId: stage?.reviewer_session_id ?? null,
      verifierSessionId: stage?.verifier_session_id ?? null,
    }
  })

  if (rows.length > 0) return rows
  return sortedStages.map((stage, index) => ({
    key: stage.stage_id,
    seq: stage.seq ?? index + 1,
    title: stage.title ?? stage.stage_id,
    criteria: (stage.exit_criteria ?? []).join('；'),
    result: stageResult(stage, undefined),
    status: taskStatusFromStage(stage.status),
    rawStageStatus: stage.status,
    producerSessionId: stage.producer_session_id ?? null,
    reviewerSessionId: stage.reviewer_session_id ?? null,
    verifierSessionId: stage.verifier_session_id ?? null,
  }))
}

export function groupTaskStatusCounts(rows: GroupTaskRow[]): Record<GroupTaskStatus, number> {
  const counts: Record<GroupTaskStatus, number> = { passed: 0, active: 0, blocked: 0, pending: 0 }
  for (const row of rows) counts[row.status] += 1
  return counts
}