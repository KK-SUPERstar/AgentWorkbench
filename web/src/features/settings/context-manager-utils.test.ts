import { describe, expect, it } from 'vitest'
import { numericField, percentToFraction } from './context-manager-utils'

describe('context manager settings utils', () => {
  it('converts percent inputs to validated fractions', () => {
    expect(percentToFraction('40', 'pre_fraction')).toBe(0.4)
    expect(percentToFraction('72.5', 'compact_fraction')).toBe(0.725)
    expect(() => percentToFraction('abc', 'pre_fraction')).toThrow(/pre_fraction/)
  })

  it('parses integer and decimal fields', () => {
    expect(numericField('12', 'keep_messages', true)).toBe(12)
    expect(numericField('30.5', 'external_timeout_s')).toBe(30.5)
    expect(() => numericField('', 'cooldown_seconds', true)).toThrow(/cooldown_seconds/)
  })
})