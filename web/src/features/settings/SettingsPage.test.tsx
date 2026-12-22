import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ModelConfig } from '../../api/types'

const mocks = vi.hoisted(() => ({
  api: {
    updateModel: vi.fn(),
    saveModel: vi.fn(),
    deleteModel: vi.fn(),
  },
  modelRows: [] as ModelConfig[],
}))

vi.mock('../../api/endpoints', () => ({ api: mocks.api }))
vi.mock('../../api/queries', () => {
  const data = { data: undefined, isLoading: false, refetch: vi.fn() }
  return {
    qk: new Proxy({}, { get: () => ['stub'] }),
    useAgents: () => data,
    useCodexAccounts: () => data,
    useGuardEvents: () => data,
    useGuardSettings: () => data,
    useHarnessTools: () => data,
    useModels: () => ({ ...data, data: mocks.modelRows }),
    useSettings: () => data,
    useWebAccounts: () => data,
  }
})

import { ModelDialog, ModelsTab } from './SettingsPage'

const model: ModelConfig = {
  id: 'm1',
  display_name: 'Reasoner',
  provider: 'openai-compatible',
  base_url: 'https://api.example.com',
  model_id: 'deepseek-reasoner',
  context_limit: 128000,
  max_output: 8192,
  timeout_s: 180,
  params: { temperature: 0.2, extra_body: { top_k: 5 } },
  capabilities: { custom_flag: true, supports_thinking: true },
  enabled: true,
}

describe('ModelDialog deep-thinking capability', () => {
  beforeEach(() => {
    mocks.api.updateModel.mockReset().mockResolvedValue({})
    mocks.api.saveModel.mockReset().mockResolvedValue({})
    mocks.api.deleteModel.mockReset().mockResolvedValue({})
    mocks.modelRows = []
  })

  it('submits existing params/capabilities with the toggled supports_thinking flag', async () => {
    render(
      <ModelDialog
        open
        model={model}
        onOpenChange={() => {}}
        onSaved={() => {}}
      />,
    )

    const toggle = screen.getByTestId('model-supports-thinking')
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(toggle)
    fireEvent.click(screen.getByRole('button', { name: /^(Save|保存)$/ }))

    await waitFor(() => expect(mocks.api.updateModel).toHaveBeenCalledTimes(1))
    const [id, body] = mocks.api.updateModel.mock.calls[0]
    expect(id).toBe('m1')
    expect(body.params).toEqual({ temperature: 0.2, extra_body: { top_k: 5 } })
    expect(body.capabilities).toEqual({ custom_flag: true, supports_thinking: false })
    // api_key left empty must not be sent on edit.
    expect(body).not.toHaveProperty('api_key')
  })
})

describe('ModelsTab delete feedback', () => {
  beforeEach(() => {
    mocks.api.updateModel.mockReset().mockResolvedValue({})
    mocks.api.saveModel.mockReset().mockResolvedValue({})
    mocks.api.deleteModel.mockReset()
    mocks.modelRows = [model]
  })

  it('surfaces the backend reason when a referenced model cannot be deleted', async () => {
    mocks.api.deleteModel.mockRejectedValue(new Error('模型仍被会话引用，不能删除'))
    const queryClient = new QueryClient()
    render(
      <QueryClientProvider client={queryClient}>
        <ModelsTab />
      </QueryClientProvider>,
    )

    fireEvent.click(screen.getByTestId('delete-model'))

    await waitFor(() => expect(mocks.api.deleteModel).toHaveBeenCalledWith('m1'))
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('Reasoner')
    expect(alert.textContent).toContain('模型仍被会话引用，不能删除')
  })
})