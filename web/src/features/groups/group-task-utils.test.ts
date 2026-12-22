import { describe, expect, it } from 'vitest'
import type { PlanItem, StageItem } from '../../api/types'
import {
  buildGroupTaskRows,
  groupTaskStatusCounts,
  parseTaskList,
  taskStatusFromStage,
} from './group-task-utils'

const item = (overrides: Partial<PlanItem> = {}): PlanItem => ({
  id: 'p1',
  title: '登录接口',
  criteria: '返回 200',
  seq: 1,
  ...overrides,
})

const stage = (overrides: Partial<StageItem> = {}): StageItem => ({
  stage_id: 's1',
  status: 'pending',
  seq: 1,
  title: '登录接口',
  plan_item_id: 'p1',
  ...overrides,
})

describe('parseTaskList', () => {
  it('parses numbered, bulleted and plain lines and drops blank/duplicate rows', () => {
    const rows = parseTaskList(`
任务清单：
1. 登录接口
2、订单列表
- 支付回调
* 登录接口
[ ] 导出报表
`)
    expect(rows.map((row) => row.title)).toEqual(['登录接口', '订单列表', '支付回调', '导出报表'])
    expect(rows.every((row) => row.criteria === '')).toBe(true)
  })

  it('parses markdown table and TSV rows while ignoring headers and pasted statuses', () => {
    const rows = parseTaskList(`| 任务 | 状态 | 验收 |
| --- | --- | --- |
| 登录接口 | 未执行 | 返回 200 |
| 订单列表 | 进行中 | 分页正常 |
任务\t状态\t判据
导出报表\t已通过\t文件可下载`)
    expect(rows).toEqual([
      { title: '登录接口', criteria: '返回 200' },
      { title: '订单列表', criteria: '分页正常' },
      { title: '导出报表', criteria: '文件可下载' },
    ])
  })
})

describe('group task rows', () => {
  it('maps stage events to passed / active / pending / blocked rows', () => {
    const rows = buildGroupTaskRows(
      [
        item({ id: 'p1', title: 'A', seq: 1 }),
        item({ id: 'p2', title: 'B', seq: 2 }),
        item({ id: 'p3', title: 'C', seq: 3 }),
        item({ id: 'p4', title: 'D', seq: 4 }),
      ],
      [
        stage({ stage_id: 's1', plan_item_id: 'p1', title: 'A', status: 'passed', seq: 1 }),
        stage({
          stage_id: 's2',
          plan_item_id: 'p2',
          title: 'B',
          status: 'in_progress',
          seq: 2,
          producer_session_id: 'sess_a',
          reviewer_session_id: 'sess_b',
        }),
        stage({ stage_id: 's3', plan_item_id: 'p3', title: 'C', status: 'pending', seq: 3 }),
        stage({ stage_id: 's4', plan_item_id: 'p4', title: 'D', status: 'rejected', seq: 4 }),
      ],
    )
    expect(rows.map((row) => row.status)).toEqual(['passed', 'active', 'pending', 'blocked'])
    expect(rows[1].producerSessionId).toBe('sess_a')
    expect(rows[1].reviewerSessionId).toBe('sess_b')
    expect(groupTaskStatusCounts(rows)).toEqual({ passed: 1, active: 1, blocked: 1, pending: 1 })
  })

  it('marks baseline items without stages as pending and falls back to matching stage title', () => {
    const rows = buildGroupTaskRows(
      [item({ id: 'p1', title: 'A', status: 'done' }), item({ id: 'p2', title: 'B', seq: 2 })],
      [stage({ plan_item_id: null, title: 'B', status: 'passed' })],
    )
    expect(rows.map((row) => row.status)).toEqual(['passed', 'passed'])
  })

  it('maps raw stage statuses to the four display buckets', () => {
    expect(taskStatusFromStage('passed')).toBe('passed')
    expect(taskStatusFromStage('awaiting_review')).toBe('active')
    expect(taskStatusFromStage('reworking')).toBe('active')
    expect(taskStatusFromStage('escalated')).toBe('blocked')
    expect(taskStatusFromStage('pending')).toBe('pending')
    expect(taskStatusFromStage(undefined)).toBe('pending')
  })
})