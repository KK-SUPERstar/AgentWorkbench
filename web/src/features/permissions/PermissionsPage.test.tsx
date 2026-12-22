import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  api: {
    permissionRequests: vi.fn(),
    createPermissionRequest: vi.fn(),
    permissionGrants: vi.fn(),
    approvePermissionRequest: vi.fn(),
    denyPermissionRequest: vi.fn(),
    escalatePermissionRequest: vi.fn(),
    revokePermissionGrant: vi.fn(),
  },
}))

vi.mock('../../api/endpoints', () => ({ api: mocks.api }))

import { PermissionsPage } from './PermissionsPage'

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <PermissionsPage />
    </QueryClientProvider>,
  )
}

describe('PermissionsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.api.permissionRequests.mockResolvedValue({
      items: [
        {
          id: 'preq_1',
          requester_session_id: 's_producer',
          permission: 'write',
          risk_tier: 'high',
          reason: '写文档',
          status: 'pending',
          scope: { paths: ['docs/**'] },
        },
      ],
    })
    mocks.api.permissionGrants.mockResolvedValue({
      items: [
        {
          id: 'perm_old',
          session_id: 's_old',
          permission: 'terminal',
          granted_by: 'user',
          legacy_broad_grant: 1,
          risk_tier: 'high',
        },
        {
          id: 'perm_revoked',
          session_id: 's_revoked',
          permission: 'write',
          granted_by: 'user',
          revoked_at: '2026-12-22T00:00:00Z',
        },
        {
          id: 'perm_scoped',
          session_id: 's_scoped',
          permission: 'write',
          granted_by: 'user',
          scope: { paths: ['src/lib/**'] },
        },
        {
          id: 'perm_expired',
          session_id: 's_expired',
          permission: 'write',
          granted_by: 'user',
          scope: { paths: ['docs/**'] },
          expires_at: '2026-12-21T00:00:00Z',
          expired: true,
        },
      ],
    })
    mocks.api.createPermissionRequest.mockResolvedValue({ request: { id: 'preq_new' } })
    mocks.api.approvePermissionRequest.mockResolvedValue({ status: 'granted' })
    mocks.api.revokePermissionGrant.mockResolvedValue({ status: 'revoked' })
  })

  it('shows pending queue, legacy hint, and calls approve/revoke', async () => {
    renderPage()
    expect(await screen.findByText('Permission approvals')).toBeTruthy()
    expect(await screen.findByText('写文档', { exact: false })).toBeTruthy()
    expect(screen.getByText('Legacy broad grant')).toBeTruthy()
    expect(screen.getByText('Revoked')).toBeTruthy()
    expect(screen.getByText('Expired')).toBeTruthy()
    expect(await screen.findByText(/src\/lib\/\*\*/)).toBeTruthy()
    expect(screen.getAllByText('Restricted scope').length).toBeGreaterThan(0)

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(mocks.api.approvePermissionRequest).toHaveBeenCalledWith('preq_1', ''))

    const revokeButtons = screen.getAllByRole('button', { name: 'Revoke' })
    fireEvent.click(revokeButtons[0])
    await waitFor(() => expect(mocks.api.revokePermissionGrant).toHaveBeenCalledWith('perm_old', ''))
  })

  it('submits a new permission request with scope paths', async () => {
    renderPage()
    expect(await screen.findByText('Permission approvals')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Requester session ID'), {
      target: { value: 's_producer' },
    })
    fireEvent.change(screen.getByLabelText('Reason'), { target: { value: '写设计文档' } })
    fireEvent.change(screen.getByLabelText(/Scope paths/), {
      target: { value: 'docs/**, src/app.py' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Submit request' }))
    await waitFor(() => expect(mocks.api.createPermissionRequest).toHaveBeenCalledWith({
      requester_session_id: 's_producer',
      permission: 'write',
      reason: '写设计文档',
      scope: { paths: ['docs/**', 'src/app.py'] },
    }))
  })

  it('separates escalated requests from the pending queue', async () => {
    mocks.api.permissionRequests.mockResolvedValue({
      items: [
        {
          id: 'preq_1', requester_session_id: 's_producer', permission: 'write',
          risk_tier: 'high', reason: '写文档', status: 'pending',
        },
        {
          id: 'preq_2', requester_session_id: 's_other', permission: 'terminal',
          risk_tier: 'high', reason: '跑测试', status: 'escalated',
          decision_reason: '需要负责人复核',
        },
      ],
    })
    renderPage()
    expect(await screen.findByText('Pending')).toBeTruthy()
    expect(await screen.findByText('Escalated for review')).toBeTruthy()
    expect(await screen.findByText(/需要负责人复核/)).toBeTruthy()
    // 已升级卡片不再显示「升级」按钮；只有 pending 卡片可再次升级。
    expect(screen.getAllByRole('button', { name: 'Escalate' })).toHaveLength(1)
  })
})