export function percentToFraction(raw: string, field: string): number {
  if (raw.trim() === '') throw new Error(`${field} is required`)
  const value = Number(raw)
  if (!Number.isFinite(value)) throw new Error(`${field} is not a valid number`)
  return Math.round(value * 100) / 10000
}

export function numericField(raw: string, field: string, integer = false): number {
  if (raw.trim() === '') throw new Error(`${field} is required`)
  const value = Number(raw)
  if (!Number.isFinite(value)) throw new Error(`${field} is not a valid number`)
  return integer ? Math.round(value) : value
}