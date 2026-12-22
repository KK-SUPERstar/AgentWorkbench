import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  api: {
    permissionRequests: vi.fn(),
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
          scope_json: { paths: ['docs/**'] },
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
      ],
    })
    mocks.api.approvePermissionRequest.mockResolvedValue({ status: 'granted' })
    mocks.api.revokePermissionGrant.mockResolvedValue({ status: 'revoked' })
  })

  it('shows pending queue, legacy hint, and calls approve/revoke', async () => {
    renderPage()
    expect(await screen.findByText('Permission approvals')).toBeTruthy()
    expect(await screen.findByText('写文档', { exact: false })).toBeTruthy()
    expect(screen.getByText('Legacy broad grant')).toBeTruthy()
    expect(screen.getByText('Revoked')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(mocks.api.approvePermissionRequest).toHaveBeenCalledWith('preq_1', ''))

    const revokeButtons = screen.getAllByRole('button', { name: 'Revoke' })
    fireEvent.click(revokeButtons[0])
    await waitFor(() => expect(mocks.api.revokePermissionGrant).toHaveBeenCalledWith('perm_old', ''))
  })
})