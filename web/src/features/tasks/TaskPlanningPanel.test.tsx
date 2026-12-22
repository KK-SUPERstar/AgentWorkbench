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
    decideTaskPlanBaseline: vi.fn(),
    setTaskPlanSettings: vi.fn(),
    lockTaskPlan: vi.fn(),
    decideTaskPlanProposal: vi.fn(),
    setTaskStages: vi.fn(),
    submitTaskStageArtifact: vi.fn(),
    decideTaskStage: vi.fn(),
    resumeTaskStage: vi.fn(),
    taskRepo: vi.fn(),
    setTaskRepo: vi.fn(),
    pushTaskGate: vi.fn(),
    revertTaskPush: vi.fn(),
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
    auto_approve_agent_plan: false,
    baseline: {
      id: 'b2',
      version: 2,
      created_by: 'user',
      created_at: '2026-12-22T00:00:00Z',
      locked: true,
      source: 'human',
      approval_status: 'approved',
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
        scope_paths: ['src/calc.py', 'tests/test_calc.py'],
        scope_limit: '仅 src/calc.py 与 tests/test_calc.py',
        trigger_intent_ref: 'sevt_unlock_1',
        verification_reports: [{
          revision: 2,
          decision: 'rework',
          requested_decision: 'pass',
          objective_passed: false,
          causal_passed: false,
          causal_consistency: {
            passed: false,
            scope_checked: true,
            failed_checks: ['within_scope'],
            checks: [
              { name: 'responds_to_ask', ok: true, source: 'llm', detail: 'responds' },
              { name: 'within_scope', ok: false, source: 'rule', detail: '越界改动：src/out_of_scope.py' },
            ],
            override_attempts: [{ check: 'within_scope', claimed_ok: true, actual_ok: false, rejected: true }],
          },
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

function renderPanel(
  sessionIds: string[] = ['s1', 's2', 's3'],
  sessionNameById = new Map([['s1', 'Producer One'], ['s2', 'Reviewer Two'], ['s3', 'Verifier Three']]),
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <TaskPlanningPanel
        taskId="t1"
        sessionIds={sessionIds}
        ownerSessionId="s1"
        sessionNameById={sessionNameById}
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
    expect(screen.getByTestId('causal-consistency')).toBeInTheDocument()
    expect(screen.getByText('因果一致性（方案 B）')).toBeInTheDocument()
    expect(screen.getByText('因果检查未通过')).toBeInTheDocument()
    expect(screen.getByText('系统规则')).toBeInTheDocument()
    expect(screen.getByText(/越界改动：src\/out_of_scope\.py/)).toBeInTheDocument()
    expect(screen.getByText(/已拒绝 LLM 覆盖规则尝试: within_scope/)).toBeInTheDocument()
  })

  it('submits artifact with auto-filled intent_ref and changed_paths for causal review', async () => {
    mocks.stages.current = {
      ...mocks.stages.current!,
      stages: [{ ...mocks.stages.current!.stages[0], status: 'unlocked' }],
    }
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: '提交产出' }))
    expect(screen.getByDisplayValue('sevt_unlock_1')).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText(/^产出引用/), { target: { value: 'commit://abc' } })
    fireEvent.change(screen.getByPlaceholderText(/changed_paths/), { target: { value: 'src/calc.py\ntests/test_calc.py' } })
    fireEvent.click(screen.getByRole('button', { name: '确认提交' }))
    await waitFor(() => {
      expect(mocks.api.submitTaskStageArtifact).toHaveBeenCalledWith('t1', 'st1', {
        ref: 'commit://abc',
        commit_sha: undefined,
        intent_ref: 'sevt_unlock_1',
        changed_paths: ['src/calc.py', 'tests/test_calc.py'],
        summary: '',
        request_review: true,
      })
    })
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

  it('renders push gate, saves repo mapping and runs push / revert controls', async () => {
    mocks.stages.current = {
      ...mocks.stages.current!,
      repo_mapping: {
        workspace_path: '/repo', repo_root: '/repo', repo_required: true,
        push_remote: 'origin', push_branch: 'main',
      },
      push_gate: {
        enabled: true, eligible: false, ok: false, all_passed: true,
        reasons: ['st1: 缺少独立 verifier 报告'],
        reason_codes: ['verifier_actor_missing'],
        blocked: true,
        commit: 'abcdef1234567890', remote: 'origin', branch: 'main',
        repo_root: '/repo', workspace_path: '/repo', workspace_scope: '.',
        latest_event: {
          event_id: 'e9', seq: 9, kind: 'artifact.push_failed',
          payload: { stage_id: 'st1', commit: 'abcdef1234567890', reasons: ['st1: 缺少独立 verifier 报告'] },
        },
        last_pushed: {
          event_id: 'e8', seq: 8, kind: 'artifact.pushed',
          payload: { stage_id: 'st1', commit: 'abcdef1234567890', remote_ref: 'origin/main', mode: 'remote' },
        },
      },
    }
    renderPanel()
    expect(screen.getByText('Push 门禁（系统控 push）')).toBeInTheDocument()
    expect(screen.getAllByText(/缺少独立 verifier 报告/).length).toBeGreaterThan(0)
    expect(screen.getByTestId('push-gate-reason-codes')).toHaveTextContent('verifier_actor_missing')

    fireEvent.click(screen.getByRole('button', { name: '保存仓库映射' }))
    await waitFor(() => {
      expect(mocks.api.setTaskRepo).toHaveBeenCalledWith('t1', {
        repo_root: '/repo', repo_required: true, push_remote: 'origin', push_branch: 'main', auto_push_on_pass: false,
      })
    })

    fireEvent.click(screen.getByRole('button', { name: '执行 / 重试 Push' }))
    await waitFor(() => expect(mocks.api.pushTaskGate).toHaveBeenCalledWith('t1'))

    fireEvent.click(screen.getByRole('button', { name: /回滚此次 push/ }))
    fireEvent.change(screen.getByPlaceholderText('回滚原因（必填）'), { target: { value: '发现回归' } })
    fireEvent.click(screen.getByRole('button', { name: '确认 Revert' }))
    await waitFor(() => {
      expect(mocks.api.revertTaskPush).toHaveBeenCalledWith('t1', {
        commit: 'abcdef1234567890', reason: '发现回归',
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

  it('disables stage planning when no independent reviewer session exists', () => {
    mocks.stages.current = {
      ...mocks.stages.current!,
      has_stage_plan: false,
      stages: [],
      events: [],
    }
    renderPanel(['s1'], new Map([['s1', 'Producer One']]))
    expect(screen.getByRole('button', { name: /按当前基线生成阶段计划/ })).toBeDisabled()
    expect(screen.getByTestId('stage-role-required-hint')).toHaveTextContent('需要三个不同会话')
  })

  it('shows a role-conflict badge when producer equals reviewer/verifier', () => {
    mocks.stages.current = {
      ...mocks.stages.current!,
      stages: [{
        ...mocks.stages.current!.stages[0],
        producer_session_id: 's1',
        reviewer_session_id: 's1',
      }],
    }
    renderPanel()
    expect(screen.getByTestId('stage-role-conflict-st1')).toHaveTextContent('身份冲突')
  })

  it('lets a confirmation stage opt out of substantive file changes and shows the badge', async () => {
    const baseStage = mocks.stages.current!.stages[0]
    mocks.stages.current = {
      ...mocks.stages.current!,
      has_stage_plan: false,
      stages: [],
    }
    const { unmount } = renderPanel()
    fireEvent.click(screen.getByTestId('no-diff-item-pi1'))
    fireEvent.click(screen.getByRole('button', { name: '按当前基线生成阶段计划' }))
    await waitFor(() => {
      expect(mocks.api.setTaskStages).toHaveBeenCalledWith('t1', expect.objectContaining({
        from_baseline: true,
        no_diff_plan_item_ids: ['pi1'],
      }))
    })
    unmount()
    mocks.stages.current = {
      ...mocks.stages.current!,
      has_stage_plan: true,
      stages: [{ ...baseStage, substantive_change_required: false }],
    }
    renderPanel()
    expect(screen.getByTestId('stage-no-diff-st1')).toHaveTextContent('无需实质文件改动')
  })

  it('distinguishes gate passed but not pushed from gate pushed', () => {
    mocks.stages.current = {
      ...mocks.stages.current!,
      repo_mapping: {
        workspace_path: '/repo', repo_root: '/repo', repo_required: true,
        push_remote: 'origin', push_branch: 'main',
      },
      push_gate: {
        enabled: true, eligible: true, ok: true, all_passed: true,
        reasons: [], reason_codes: [], blocked: false,
        commit: 'abcdef1234567890', remote: 'origin', branch: 'main',
        repo_root: '/repo', workspace_path: '/repo', workspace_scope: '.',
      },
    }
    const { unmount } = renderPanel()
    expect(screen.getByTestId('push-gate-status')).toHaveTextContent('门禁通过 · 待推送')
    unmount()
    mocks.stages.current = {
      ...mocks.stages.current!,
      push_gate: {
        ...mocks.stages.current!.push_gate!,
        last_pushed: {
          event_id: 'e10', seq: 10, kind: 'artifact.pushed',
          payload: { stage_id: 'st1', commit: 'abcdef1234567890' },
        },
      },
    }
    renderPanel()
    expect(screen.getByTestId('push-gate-status')).toHaveTextContent('已推送')
  })

  it('approves or rejects a pending agent baseline from the planning panel', async () => {
    const basePlan = mocks.plan.current!
    mocks.plan.current = {
      ...basePlan,
      locked: false,
      baseline: {
        ...basePlan.baseline!,
        version: 1,
        created_by: 's1',
        locked: false,
        source: 'agent',
        approval_status: 'pending_approval',
        approved_by: '',
        items: [{ id: 'a1', title: 'Agent 提案条目', criteria: '审批标准' }],
      },
      items: [],
      proposals: [],
      baseline_history: [{
        id: 'b1', version: 1, item_count: 1, is_current: true, locked: false,
        source: 'agent', approval_status: 'pending_approval',
      }],
    }
    mocks.stages.current = {
      ...mocks.stages.current!,
      has_stage_plan: false,
      stages: [],
      events: [],
    }
    const { unmount } = renderPanel()
    expect(screen.getByTestId('baseline-pending-panel')).toHaveTextContent('等待人工批准')
    expect(screen.getAllByText('Agent 提案条目').length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: /生成阶段计划/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '批准基线' }))
    await waitFor(() => {
      expect(mocks.api.decideTaskPlanBaseline).toHaveBeenCalledWith('t1', { decision: 'accept' })
    })
    unmount()

    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: '驳回基线' }))
    fireEvent.change(screen.getByTestId('baseline-reject-reason'), { target: { value: '偏离目标' } })
    fireEvent.click(screen.getByRole('button', { name: '驳回基线' }))
    await waitFor(() => {
      expect(mocks.api.decideTaskPlanBaseline).toHaveBeenCalledWith('t1', { decision: 'reject', reason: '偏离目标' })
    })
  })

  it('saves approval_policy, approver session and requires_human_approval whitelist', async () => {
    const basePlan = mocks.plan.current!
    mocks.plan.current = {
      ...basePlan,
      locked: false,
      baseline: {
        ...basePlan.baseline!,
        version: 1, source: 'agent', approval_status: 'rejected', locked: false,
      },
      items: [],
      proposals: [],
      approval_policy: 'human_only',
      configured_approval_policy: 'human_only',
      approver_session_id: '',
      requires_human_approval: [],
    }
    const { unmount } = renderPanel()
    expect(screen.getByTestId('baseline-rejected-panel')).toHaveTextContent('已被驳回')
    const policySelect = screen.getByTestId('approval-policy-select') as HTMLSelectElement
    expect(policySelect.value).toBe('human_only')
    fireEvent.change(policySelect, { target: { value: 'agent_reviewer' } })
    await waitFor(() => {
      expect(mocks.api.setTaskPlanSettings).toHaveBeenCalledWith('t1', {
        approval_policy: 'agent_reviewer', approver_session_id: 's2',
      })
    })
    const veto = screen.getByTestId('requires-human-baseline') as HTMLInputElement
    expect(veto.checked).toBe(false)
    fireEvent.click(veto)
    await waitFor(() => {
      expect(mocks.api.setTaskPlanSettings).toHaveBeenCalledWith('t1', {
        requires_human_approval: ['baseline'],
      })
    })
    unmount()
  })

  it('shows designated approver and escalated-to-human hints for pending agent baselines', () => {
    const basePlan = mocks.plan.current!
    mocks.plan.current = {
      ...basePlan,
      locked: false,
      approval_policy: 'agent_reviewer',
      configured_approval_policy: 'agent_reviewer',
      approver_session_id: 's2',
      requires_human_approval: [],
      baseline: {
        ...basePlan.baseline!,
        version: 1, created_by: 's1', source: 'agent', approval_status: 'pending_approval', locked: false,
        items: [{ id: 'a1', title: 'Agent 提案条目', criteria: '审批标准' }],
      },
      items: [],
      proposals: [],
      plan_events: [],
    }
    const { unmount } = renderPanel()
    expect(screen.getByTestId('baseline-pending-title')).toHaveTextContent('只读审批者 Reviewer Two')
    unmount()

    mocks.plan.current = {
      ...mocks.plan.current!,
      plan_events: [{
        kind: 'plan.baseline_escalated',
        payload: { baseline_id: basePlan.baseline!.id },
      }],
    }
    renderPanel()
    expect(screen.getByTestId('baseline-pending-title')).toHaveTextContent('升级人工裁决')
  })

  it('saves repo mapping with auto_push_on_pass toggle (off by default)', async () => {
    mocks.stages.current = {
      ...mocks.stages.current!,
      repo_mapping: {
        repo_root: '/tmp/repo', repo_required: true,
        push_remote: 'origin', push_branch: 'main', auto_push_on_pass: false,
      },
    }
    renderPanel()
    const checkbox = screen.getByTestId('auto-push-on-pass')
    expect(checkbox).not.toBeChecked()
    fireEvent.click(checkbox)
    expect(checkbox).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: '保存仓库映射' }))
    await waitFor(() => {
      expect(mocks.api.setTaskRepo).toHaveBeenCalledWith('t1', expect.objectContaining({
        repo_required: true,
        push_remote: 'origin',
        push_branch: 'main',
        auto_push_on_pass: true,
      }))
    })
  })
})