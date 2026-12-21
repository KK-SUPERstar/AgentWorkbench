import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAppStore } from '../../stores/app'
import type { StageSync, TaskPlan } from '../../api/types'

const mocks = vi.hoisted(() => ({
  plan: { current: null as TaskPlan | null },
  stages: { current: null as StageSync | null },
  api: {
    setTaskPlanBaseline: vi.fn(),
    lockTaskPlan: vi.fn(),
    decideTaskPlanProposal: vi.fn(),
    setTaskStages: vi.fn(),
    submitTaskStageArtifact: vi.fn(),
    decideTaskStage: vi.fn(),
    resumeTaskStage: vi.fn(),
  },
}))

vi.mock('../../api/endpoints', () => ({ api: mocks.api }))
vi.mock('../../api/queries', () => ({
  qk: {
    taskPlan: (id: string) => ['task-plan', id],
    taskStages: (id: string) => ['task-stages', id],
    task: (id: string) => ['task', id],
    tasks: (filters: string) => ['tasks', filters],
  },
  useTaskPlan: () => ({ data: mocks.plan.current, isLoading: false }),
  useTaskStages: () => ({ data: mocks.stages.current, isLoading: false }),
}))

import { TaskPlanningPanel } from './TaskPlanningPanel'

function seed() {
  mocks.plan.current = {
    task_id: 't1',
    locked: true,
    baseline: {
      id: 'b2',
      version: 2,
      created_by: 'user',
      created_at: '2026-12-22T00:00:00Z',
      locked: true,
      items: [
        { id: 'pi1', title: '人类基线条目', criteria: '基线验收', locked: true },
        { id: 'pi2', title: '第二条基线', criteria: '', locked: true },
      ],
    },
    baseline_history: [
      { id: 'b1', version: 1, item_count: 1, is_current: false, locked: false },
      { id: 'b2', version: 2, item_count: 2, is_current: true, locked: true },
    ],
    items: [
      { id: 'pi1', title: '人类基线条目', criteria: '基线验收', source: 'human', revision: 2, locked: true, seq: 1, status: 'pending' },
      { id: 'ai1', title: 'Agent 迭代条目', criteria: '迭代验收', source: 'agent', revision: 2, parent_item_id: 'pi1', reason: '补齐边界', seq: 1001, status: 'pending' },
    ],
    proposals: [
      {
        id: 'p1',
        title: '待审提案',
        criteria: '审批后生效',
        source: 'agent',
        approval_status: 'pending_approval',
        revision: 2,
        patch: { action: 'add' },
        reason: '补充验收',
      },
    ],
    superseded: [
      { id: 'old1', title: '已替代条目', source: 'human', revision: 1, superseded_by: 'ai1' },
    ],
    plan_events: [],
  }
  mocks.stages.current = {
    task_id: 't1',
    stream_version: 5,
    has_stage_plan: true,
    completed: false,
    stages: [
      {
        stage_id: 'st1',
        seq: 1,
        title: '实现规划层',
        status: 'awaiting_review',
        current_revision: 2,
        attempt: 1,
        max_rework: 2,
        max_reject: 1,
        producer_session_id: 's1',
        reviewer_session_id: 's2',
        exit_criteria: ['单测通过'],
        artifacts: [{ revision: 2, ref: 'artifact://st1/v2', summary: '已补齐' }],
        reviews: [{ decision: 'rework', revision: 1, feedback: { reason: '缺少测试' } }],
        baseline_paths: ['tests/baseline'],
        baseline_commit: 'abc1234',
        verification_reports: [{
          revision: 2,
          decision: 'rework',
          requested_decision: 'pass',
          objective_passed: false,
          summary: 'unittest failed',
          checks: [{
            name: 'test',
            cmd: 'python -m pytest -q tests/baseline',
            exit_code: 1,
            summary: '1 failed',
            evidence: 'artifact://run/9',
          }],
          suggestions: [{
            failed_criteria: '基线单测通过',
            reason: 'test_calc failed',
            expected_change: '修复 calc',
            scope_limit: '仅 src/calc.py',
          }],
          replay: {
            commit: 'abc1234',
            env: { verified_at: '2026-12-22T10:00:00Z' },
            commands: ['python -m pytest -q tests/baseline'],
          },
        }],
      },
      {
        stage_id: 'st2',
        seq: 2,
        title: '实现事件同步',
        status: 'pending',
        current_revision: 0,
        depends_on: ['st1'],
      },
    ],
    events: [
      { event_id: 'e1', seq: 1, kind: 'stage.planned', actor_source: 'human' },
      { event_id: 'e2', seq: 2, kind: 'review.decided', revision: 1, payload: { stage_id: 'st1', decision: 'rework', revision: 1, feedback: { reason: '缺少测试' } } },
    ],
  }
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <TaskPlanningPanel
        taskId="t1"
        sessionIds={['s1', 's2']}
        ownerSessionId="s1"
        sessionNameById={new Map([['s1', 'Producer One'], ['s2', 'Reviewer Two']])}
      />
    </QueryClientProvider>,
  )
}

describe('TaskPlanningPanel', () => {
  beforeEach(() => {
    seed()
    vi.clearAllMocks()
    useAppStore.setState((state) => ({ prefs: { ...state.prefs, language: 'zh' } }))
    for (const fn of Object.values(mocks.api)) fn.mockResolvedValue({})
  })

  it('renders double-layer plan, read-only baseline and stage timeline', () => {
    renderPanel()
    expect(screen.getByText('任务规划（双层模型）')).toBeInTheDocument()
    expect(screen.getAllByText('基线 v2').length).toBeGreaterThan(0)
    expect(screen.getByText('Agent 迭代条目')).toBeInTheDocument()
    expect(screen.getByText('待审提案')).toBeInTheDocument()
    expect(screen.getByText('已替代条目')).toBeInTheDocument()
    expect(screen.getByText('只读基线')).toBeInTheDocument()
    expect(screen.getByText('实现规划层')).toBeInTheDocument()
    expect(screen.getByText(/Producer One/)).toBeInTheDocument()
    expect(screen.getByText(/等待评审：实现规划层/)).toBeInTheDocument()
    expect(screen.getAllByText(/缺少测试/).length).toBeGreaterThan(0)
    expect(screen.getByText('review.decided')).toBeInTheDocument()
    expect(screen.getByText(/流版本 v5/)).toBeInTheDocument()
    expect(screen.getByText('验证报告')).toBeInTheDocument()
    expect(screen.getAllByText(/客观检查失败/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/test_calc failed/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/修复 calc/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/仅 src\/calc\.py/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/python -m pytest -q tests\/baseline/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/artifact:\/\/run\/9/).length).toBeGreaterThan(0)
  })

  it('approves a pending proposal and submits a review decision', async () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: '批准' }))
    await waitFor(() => {
      expect(mocks.api.decideTaskPlanProposal).toHaveBeenCalledWith('t1', 'p1', { decision: 'accept' })
    })

    fireEvent.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByText('单测通过')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '确认提交' }))
    await waitFor(() => {
      expect(mocks.api.decideTaskStage).toHaveBeenCalledWith('t1', 'st1', {
        revision: 2,
        decision: 'pass',
        feedback: { reason: '' },
      })
    })
  })

  it('opens baseline editor and saves a new version', async () => {
    mocks.plan.current = { ...mocks.plan.current!, locked: false, baseline: { ...mocks.plan.current!.baseline!, locked: false } }
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /编辑基线/ }))
    const titleInputs = screen.getAllByPlaceholderText('条目标题') as HTMLInputElement[]
    fireEvent.change(titleInputs[0], { target: { value: '人类基线条目 v3' } })
    fireEvent.click(screen.getByRole('button', { name: '保存为新版本' }))
    await waitFor(() => {
      expect(mocks.api.setTaskPlanBaseline).toHaveBeenCalledWith('t1', {
        items: [
          { id: 'pi1', title: '人类基线条目 v3', criteria: '基线验收' },
          { id: 'pi2', title: '第二条基线', criteria: '' },
        ],
      })
    })
  })
})