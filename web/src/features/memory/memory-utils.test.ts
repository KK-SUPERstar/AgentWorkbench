import { describe, expect, it } from 'vitest'
import { isMemorySpaceArchived } from './memory-utils'

describe('memory space archived state', () => {
  it('uses the backend status/archived_at fields, not a legacy archived boolean', () => {
    expect(isMemorySpaceArchived({ status: 'active', archived_at: null })).toBe(false)
    expect(isMemorySpaceArchived({ status: 'archived', archived_at: null })).toBe(true)
    expect(isMemorySpaceArchived({ status: 'active', archived_at: '2026-12-22T00:00:00Z' })).toBe(true)
    expect(isMemorySpaceArchived(null)).toBe(false)
  })
})
