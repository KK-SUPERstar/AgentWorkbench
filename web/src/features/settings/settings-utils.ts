export const RUNTIME_KEY_LABELS: Record<string, string> = {
  project_id: 'settings.runtime.projectId',
  max_concurrent_inference: 'settings.runtime.maxConcurrent',
  memory_auto_record: 'settings.runtime.memoryAutoRecord',
  ui_scale: 'settings.runtime.uiScale',
  sidebar_width: 'settings.runtime.sidebarWidth',
  inspector_width: 'settings.runtime.inspectorWidth',
  web_home_mode: 'settings.runtime.webHomeMode',
  codex_home_mode: 'settings.runtime.codexHomeMode',
}

export function runtimeKeyLabel(key: string): string {
  return RUNTIME_KEY_LABELS[key] ?? key
}

export function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

export function parseJsonLoose(text: string): unknown {
  const trimmed = text.trim()
  if (!trimmed) return null
  try {
    return JSON.parse(trimmed)
  } catch {
    // Single-word scalars are common manual edits (true/false/numbers).
    if (/^-?\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed)
    if (trimmed === 'true') return true
    if (trimmed === 'false') return false
    return trimmed
  }
}


export const AGENT_ROLE_PRESETS = [
  { value: 'worker', labelKey: 'settings.agentRole.worker' },
  { value: 'researcher', labelKey: 'settings.agentRole.researcher' },
  { value: 'architect', labelKey: 'settings.agentRole.architect' },
  { value: 'engineer', labelKey: 'settings.agentRole.engineer' },
  { value: 'reviewer', labelKey: 'settings.agentRole.reviewer' },
  { value: 'verifier', labelKey: 'settings.agentRole.verifier' },
  { value: 'coordinator', labelKey: 'settings.agentRole.coordinator' },
] as const

export const AGENT_MODE_PRESETS = [
  { value: 'agent', labelKey: 'settings.agentMode.agent' },
  { value: 'chat_reviewer', labelKey: 'settings.agentMode.chatReviewer' },
] as const

export const REVIEWER_SLOT_PRESETS = [
  { value: '', labelKey: 'settings.reviewerSlot.none' },
  { value: 'reviewer_a', labelKey: 'settings.reviewerSlot.reviewerA' },
  { value: 'reviewer_b', labelKey: 'settings.reviewerSlot.reviewerB' },
] as const

export const AGENT_PERMISSION_KEYS = ['read', 'write', 'terminal', 'dangerous'] as const

export const DEFAULT_AGENT_PERMISSIONS: Record<string, boolean> = {
  read: true,
  write: false,
  terminal: false,
  dangerous: false,
}

export const GUARD_INT_LIMITS = {
  repeat_tool_threshold: { min: 1, max: 1000 },
  repeat_window: { min: 1, max: 86400 },
} as const

export function parseGuardPositiveInt(
  raw: unknown,
  limits: { min: number; max: number },
): number | null {
  if (raw === null || raw === undefined) return null
  if (typeof raw === 'string' && raw.trim() === '') return null
  const value = typeof raw === 'number' ? raw : Number(raw)
  if (!Number.isInteger(value) || value < limits.min || value > limits.max) return null
  return value
}
