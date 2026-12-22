import { describe, expect, it } from 'vitest'
import {
  GUARD_INT_LIMITS,
  formatJson,
  parseGuardPositiveInt,
  parseJsonLoose,
  runtimeKeyLabel,
} from './settings-utils'

describe('runtime key labels', () => {
  it('maps known runtime keys and falls back to the raw key', () => {
    expect(runtimeKeyLabel('project_id')).toBe('settings.runtime.projectId')
    expect(runtimeKeyLabel('sidebar_width')).toBe('settings.runtime.sidebarWidth')
    expect(runtimeKeyLabel('unknown_key')).toBe('unknown_key')
  })
})

describe('json helpers', () => {
  it('formats objects and survives cycles', () => {
    expect(formatJson({ a: 1 })).toBe('{\n  "a": 1\n}')
    const cyclic: Record<string, unknown> = {}
    cyclic.self = cyclic
    expect(typeof formatJson(cyclic)).toBe('string')
  })

  it('parses strict JSON and loose scalars', () => {
    expect(parseJsonLoose('{"a":1}')).toEqual({ a: 1 })
    expect(parseJsonLoose('42')).toBe(42)
    expect(parseJsonLoose('true')).toBe(true)
    expect(parseJsonLoose('text')).toBe('text')
    expect(parseJsonLoose('')).toBeNull()
  })
})

describe('guard numeric inputs', () => {
  it('rejects empty/zero/negative/non-integer/out-of-range values', () => {
    for (const raw of ['', '   ', 0, -1, 1.5, 'abc', null, undefined, 1001]) {
      expect(parseGuardPositiveInt(raw, GUARD_INT_LIMITS.repeat_tool_threshold)).toBeNull()
    }
    expect(parseGuardPositiveInt('3', GUARD_INT_LIMITS.repeat_tool_threshold)).toBe(3)
    expect(parseGuardPositiveInt(12, GUARD_INT_LIMITS.repeat_window)).toBe(12)
    expect(parseGuardPositiveInt(86401, GUARD_INT_LIMITS.repeat_window)).toBeNull()
  })
})
