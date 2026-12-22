import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PlanItem, StageItem } from '../../api/types'

const mocks = vi.hoisted(() => ({
  api: {
    setTaskPlanBaseline: vi.fn(),
    setTaskStages: vi.fn(),
  },
  plan: { items: [] as PlanItem[], baseline: null as null | { approval_status?: string } },
  stages: {
    stages: [] as StageItem[],
    has_stage_plan: false,
    stream_version: 0,
    events: [] as unknown[],
  },
  task: { owner_session_id: 'sess_a' },
}))

vi.mock('../../api/endpoints', () => ({ api: mocks.api }))
vi.mock('../../api/queries', () => {
  const qk = new Proxy({}, {
    get: (_target, key) => (...args: unknown[]) => [String(key), ...args],
  })
  return {
    qk,
    useTask: () => ({ data: mocks.task }),
    useTaskPlan: () => ({ data: mocks.plan }),
    useTaskStages: () => ({ data: mocks.stages }),
  }
})

import { GroupTaskBoard } from './GroupTaskBoard'

function renderBoard() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <GroupTaskBoard
        taskId="task_1"
        memberSessionIds={['sess_a', 'sess_b', 'sess_c']}
        sessionNameById={new Map([['sess_a', '执行员'], ['sess_b', '审阅员'], ['sess_c', '验证员']])}
      />
    </QueryClientProvider>,
  )
}

describe('GroupTaskBoard', () => {
  beforeEach(() => {
    mocks.api.setTaskPlanBaseline.mockReset().mockResolvedValue({})
    mocks.api.setTaskStages.mockReset().mockResolvedValue({})
    mocks.plan = { items: [], baseline: null }
    mocks.stages = { stages: [], has_stage_plan: false, stream_version: 0, events: [] }
    mocks.task = { owner_session_id: 'sess_a' }
  })

  it('turns a pasted list into a structured preview table and saves baseline items', async () => {
    const { container } = renderBoard()
    fireEvent.change(screen.getByTestId('group-task-paste'), {
      target: { value: '1. 登录接口\n2. 订单列表 | 分页返回 200' },
    })

    const previewRows = container.querySelectorAll('tbody tr')
    expect(previewRows).toHaveLength(2)
    expect(previewRows[0].textContent).toContain('登录接口')
    expect(previewRows[1].textContent).toContain('订单列表')
    expect(previewRows[1].textContent).toContain('分页返回 200')
    expect(Array.from(previewRows).every((row) => row.getAttribute('data-status') === 'pending')).toBe(true)

    fireEvent.click(screen.getByTestId('save-group-task-list'))
    await waitFor(() => expect(mocks.api.setTaskPlanBaseline).toHaveBeenCalledWith('task_1', {
      items: [
        { title: '登录接口', criteria: '' },
        { title: '订单列表', criteria: '分页返回 200' },
      ],
    }))
  })

  it('renders passed / active / pending rows from stages and generates stages with distinct sessions', async () => {
    const items: PlanItem[] = [
      { id: 'p1', title: 'A', seq: 1, criteria: 'a', status: 'done' },
      { id: 'p2', title: 'B', seq: 2, criteria: 'b', status: 'pending' },
      { id: 'p3', title: 'C', seq: 3, criteria: 'c', status: 'pending' },
    ]
    const stages: StageItem[] = [
      { stage_id: 's1', title: 'A', plan_item_id: 'p1', seq: 1, status: 'passed' },
      {
        stage_id: 's2', title: 'B', plan_item_id: 'p2', seq: 2, status: 'unlocked',
        producer_session_id: 'sess_a', reviewer_session_id: 'sess_b',
      },
      { stage_id: 's3', title: 'C', plan_item_id: 'p3', seq: 3, status: 'pending' },
    ]
    mocks.plan = { items, baseline: { approval_status: 'approved' } }
    mocks.stages = { stages: [], has_stage_plan: false, stream_version: 0, events: [] }
    const { container, rerender } = renderBoard()

    // First render has no stage plan yet: generate it from the baseline.
    fireEvent.click(screen.getByTestId('plan-group-task-stages'))
    await waitFor(() => expect(mocks.api.setTaskStages).toHaveBeenCalledWith('task_1', {
      from_baseline: true,
      producer_session_id: 'sess_a',
      reviewer_session_id: 'sess_b',
      verifier_session_id: 'sess_c',
    }))

    mocks.stages = { stages, has_stage_plan: true, stream_version: 4, events: [{}, {}, {}, {}] }
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <GroupTaskBoard
          taskId="task_1"
          memberSessionIds={['sess_a', 'sess_b', 'sess_c']}
          sessionNameById={new Map([['sess_a', '执行员'], ['sess_b', '审阅员'], ['sess_c', '验证员']])}
        />
      </QueryClientProvider>,
    )
    // Note: query cache invalidation may keep the same client; data mock is read synchronously on rerender.
    const rows = container.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(3)
    expect(Array.from(rows).map((row) => row.getAttribute('data-status'))).toEqual(['passed', 'active', 'pending'])
    expect(rows[1].textContent).toContain('执行员 → 审阅员')
  })
})