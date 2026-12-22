import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Group } from '../../api/types'

const mocks = vi.hoisted(() => ({
  api: {
    updateGroup: vi.fn(),
    groupWorkspace: vi.fn(),
    setMemberIntents: vi.fn(),
    setMemberPolicy: vi.fn(),
  },
}))

vi.mock('../../api/endpoints', () => ({ api: mocks.api }))
vi.mock('../../api/queries', () => ({
  qk: {
    groups: ['groups'],
    group: (id: string) => ['group', id],
    groupProgress: (id: string) => ['group-progress', id],
  },
}))

import { EditGroupDialog } from './EditGroupDialog'

const group: Group = {
  id: 'g1',
  name: '交付群',
  objective: '交付需求',
  status: 'idle',
  workspace_path: 'G:\\repo',
  max_rounds: 3,
  retry_limit: 2,
  auto_relay: false,
  members: [
    { session_id: 'u1', role: 'user', speak_order: 0, name: '我' },
    {
      session_id: 's1',
      role: 'speaker',
      speak_order: 1,
      name: '架构师',
      member_intent: {
        role: '架构师',
        goal: '给出技术方案',
        scope: '只读',
        done_criteria: '方案可执行',
        handoff_rule: '交给实现者',
      },
    },
  ],
}

describe('EditGroupDialog structured member intent role', () => {
  beforeEach(() => {
    mocks.api.updateGroup.mockReset().mockResolvedValue({})
    mocks.api.groupWorkspace.mockReset().mockResolvedValue({})
    mocks.api.setMemberIntents.mockReset().mockResolvedValue({})
    mocks.api.setMemberPolicy.mockReset().mockResolvedValue({})
  })

  it('shows business role input and submits edited role with the structured intent', async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <EditGroupDialog group={group} running={false} onOpenChange={() => {}} />
      </QueryClientProvider>,
    )

    const roleInput = screen.getByTestId('member-intent-role-s1')
    expect(roleInput).toHaveValue('架构师')
    expect(screen.getByLabelText(/Business role|业务角色/)).toBeInTheDocument()

    fireEvent.change(roleInput, { target: { value: '产品经理' } })
    fireEvent.click(
      screen
        .getAllByRole('button', { name: /^(Save|保存)$/ })
        .at(-1)!,
    )

    await waitFor(() => expect(mocks.api.setMemberIntents).toHaveBeenCalledTimes(1))
    const payload = mocks.api.setMemberIntents.mock.calls[0][1]
    expect(payload.s1).toMatchObject({
      role: '产品经理',
      goal: '给出技术方案',
      scope: '只读',
      done_criteria: '方案可执行',
      handoff_rule: '交给实现者',
    })
  })

  it('toggles member thinking only when the model declares support', async () => {
    const capable: Group = {
      ...group,
      members: (group.members ?? []).map((m) => (
        m.session_id === 's1' ? { ...m, model_supports_thinking: true } : m
      )),
    }
    render(
      <QueryClientProvider client={new QueryClient()}>
        <EditGroupDialog group={capable} running={false} onOpenChange={() => {}} />
      </QueryClientProvider>,
    )

    const toggle = screen.getByTestId('member-thinking-s1')
    expect(toggle).not.toBeDisabled()
    fireEvent.click(toggle)
    fireEvent.click(
      screen
        .getAllByRole('button', { name: /^(Save|保存)$/ })
        .at(-1)!,
    )

    await waitFor(() => expect(mocks.api.setMemberIntents).toHaveBeenCalledTimes(1))
    const payload = mocks.api.setMemberIntents.mock.calls[0][1]
    expect(payload.s1).toMatchObject({ thinking: 'high' })
  })
})