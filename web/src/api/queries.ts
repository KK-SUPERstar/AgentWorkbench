import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { api } from './endpoints'
import { translate } from '../lib/i18n'
import { useAppStore } from '../stores/app'
import type { GroupMessage, UnifiedMessage } from './types'

export const qk = {
  health: ['health'] as const,
  systemInfo: ['system-info'] as const,
  systemStats: ['system-stats'] as const,
  systemMetrics: ['system-metrics'] as const,
  crash: ['crash'] as const,
  logs: (category: string) => ['logs', category] as const,
  trace: (id: string) => ['trace', id] as const,
  sessions: (includeArchived = false) => ['sessions', includeArchived] as const,
  session: (id: string) => ['session', id] as const,
  context: (id: string) => ['context', id] as const,
  messages: (conversationId: string) => ['messages', conversationId] as const,
  messageDetail: (messageId: string) => ['message-detail', messageId] as const,
  metrics: (id: string) => ['metrics', id] as const,
  index: (id: string) => ['index', id] as const,
  errors: (id: string) => ['errors', id] as const,
  events: (id: string) => ['events', id] as const,
  toolCalls: (id: string) => ['tool-calls', id] as const,
  permissions: (id: string) => ['permissions', id] as const,
  collaborations: ['collaborations'] as const,
  sessionCollaborations: (id: string) => ['session-collaborations', id] as const,
  edges: (id: string) => ['edges', id] as const,
  signals: (id: string) => ['signals', id] as const,
  subscriptions: (id: string) => ['subscriptions', id] as const,
  subscriptionStatus: (id: string) => ['subscription-status', id] as const,
  inbox: (id: string) => ['inbox', id] as const,
  groups: ['groups'] as const,
  group: (id: string) => ['group', id] as const,
  groupProgress: (id: string) => ['group-progress', id] as const,
  tasks: (filters: string) => ['tasks', filters] as const,
  task: (id: string) => ['task', id] as const,
  taskBudget: (id: string) => ['task-budget', id] as const,
  taskUsage: (id: string) => ['task-usage', id] as const,
  taskTurns: (id: string) => ['task-turns', id] as const,
  taskDeliveries: (id: string) => ['task-deliveries', id] as const,
  taskBudgetEvents: (id: string) => ['task-budget-events', id] as const,
  taskSessions: (id: string) => ['task-sessions', id] as const,
  taskPlan: (id: string) => ['task-plan', id] as const,
  taskStages: (id: string) => ['task-stages', id] as const,
  recovery: ['recovery'] as const,
  uncertain: ['uncertain'] as const,
  verifications: ['verifications'] as const,
  supervisors: ['supervisors'] as const,
  permissionRequests: (status = 'pending,escalated') => ['permission-requests', status] as const,
  permissionGrants: (sessionId?: string) => ['permission-grants', sessionId ?? 'all'] as const,
  alerts: (id?: string) => ['alerts', id ?? 'all'] as const,
  digest: (id: string, target?: string) => ['digest', id, target ?? ''] as const,
  supervisorForSession: (id: string) => ['supervisor-session', id] as const,
  memorySpaces: (kind?: string) => ['memory-spaces', kind ?? 'all'] as const,
  memoryEntries: (spaceId: string, query?: string) => ['memory-entries', spaceId, query ?? ''] as const,
  memoryGrants: ['memory-grants'] as const,
  memoryAudit: ['memory-audit'] as const,
  memorySettings: ['memory-settings'] as const,
  memoryFiles: ['memory-files'] as const,
  memoryScopes: ['memory-scopes'] as const,
  memoryArchives: ['memory-archives'] as const,
  memoryArchiveImportTargets: ['memory-archive-import-targets'] as const,
  memoryMembers: (spaceId: string) => ['memory-members', spaceId] as const,
  models: (enabledOnly = false) => ['models', enabledOnly] as const,
  apiModels: ['api-models'] as const,
  agents: (includeArchived = false) => ['agents', includeArchived] as const,
  webAccounts: ['web-accounts'] as const,
  codexAccounts: ['codex-accounts'] as const,
  settings: ['settings'] as const,
  guardSettings: ['guard-settings'] as const,
  guardEvents: (sessionId?: string) => ['guard-events', sessionId ?? 'all'] as const,
  harnessTools: ['harness-tools'] as const,
  harnessSettings: (engine: string) => ['harness-settings', engine] as const,
  contextManagerSettings: ['context-manager-settings'] as const,
}

export function useSessions(includeArchived = false) {
  return useQuery({
    queryKey: qk.sessions(includeArchived),
    queryFn: () => api.sessions(includeArchived).then((r) => r.items),
    staleTime: 5_000,
  })
}

export function useSessionContext(id: string | null) {
  return useQuery({
    queryKey: qk.context(id ?? ''),
    queryFn: () => api.sessionContext(id as string),
    enabled: Boolean(id),
    staleTime: 3_000,
  })
}

export function useSessionMetrics(id: string | null) {
  return useQuery({
    queryKey: qk.metrics(id ?? ''),
    queryFn: () => api.sessionMetrics(id as string),
    enabled: Boolean(id),
    staleTime: 10_000,
  })
}

/** F-06：SignalHub 协作成员信号（成员状态/age/stale），InspectorPanel 展示。 */
export function useSessionSignals(id: string | null) {
  return useQuery({
    queryKey: qk.signals(id ?? ''),
    queryFn: () => api.sessionSignals(id as string).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 3_000,
    refetchInterval: 5_000,
  })
}

/** F-04：会话订阅列表（观察/唤醒规则）。 */
export function useSubscriptions(id: string | null) {
  return useQuery({
    queryKey: qk.subscriptions(id ?? ''),
    queryFn: () => api.subscriptions(id as string).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 3_000,
  })
}

/** F-04：会话订阅收件箱（已接收事件）。 */
export function useSubscriptionInbox(id: string | null, limit = 30) {
  return useQuery({
    queryKey: qk.inbox(id ?? ''),
    queryFn: () => api.subscriptionInbox(id as string, limit).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 3_000,
  })
}

/** F-04：会话订阅整体状态（watching / paused / blocked）。 */
export function useSubscriptionStatus(id: string | null) {
  return useQuery({
    queryKey: qk.subscriptionStatus(id ?? ''),
    queryFn: () => api.subscriptionStatus(id as string),
    enabled: Boolean(id),
    staleTime: 3_000,
    refetchInterval: 10_000,
  })
}

export function useSessionErrors(id: string | null) {
  return useQuery({
    queryKey: qk.errors(id ?? ''),
    queryFn: () => api.sessionErrors(id as string),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useSessionIndex(id: string | null) {
  return useQuery({
    queryKey: qk.index(id ?? ''),
    queryFn: () => api.harnessIndex(id as string),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useSessionToolCalls(id: string | null) {
  return useQuery({
    queryKey: qk.toolCalls(id ?? ''),
    queryFn: () => api.sessionToolCalls(id as string).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 10_000,
  })
}

export function useSessionEvents(id: string | null, limit = 200) {
  return useQuery({
    queryKey: qk.events(id ?? ''),
    queryFn: () => api.sessionEvents(id as string, undefined, limit).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

/** Unified timeline messages with cursor pagination (older pages first). */
export function useConversationMessages(conversationId: string | null, limit = 60) {
  return useInfiniteQuery({
    queryKey: qk.messages(conversationId ?? ''),
    queryFn: ({ pageParam }) =>
      api.conversationMessages(conversationId as string, {
        limit,
        before: pageParam as number | undefined,
      }),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => (last.has_more ? (last.next_before ?? undefined) : undefined),
    enabled: Boolean(conversationId),
    staleTime: 3_000,
  })
}

export function flattenMessages(
  pages: { items: UnifiedMessage[] }[] | undefined,
): UnifiedMessage[] {
  if (!pages) return []
  const merged: UnifiedMessage[] = []
  const seen = new Set<string>()
  // Pages arrive newest→older; render oldest→newest.
  for (let i = pages.length - 1; i >= 0; i -= 1) {
    for (const message of pages[i].items) {
      if (seen.has(message.message_id)) continue
      seen.add(message.message_id)
      merged.push(message)
    }
  }
  return merged
}

export function useGroups() {
  return useQuery({
    queryKey: qk.groups,
    queryFn: () => api.groups().then((r) => r.items),
    staleTime: 5_000,
  })
}

export function useGroup(id: string | null) {
  return useQuery({
    queryKey: qk.group(id ?? ''),
    queryFn: () => api.group(id as string),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useGroupProgress(id: string | null) {
  return useQuery({
    queryKey: qk.groupProgress(id ?? ''),
    queryFn: () => api.groupProgress(id as string),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useGroupMessages(id: string | null) {
  return useQuery({
    queryKey: qk.messages(id ? `group:${id}` : 'group:'),
    queryFn: () => api.groupMessages(id as string).then((r) => r.items as GroupMessage[]),
    enabled: Boolean(id),
    staleTime: 2_000,
  })
}

export function useCollaborations() {
  return useQuery({
    queryKey: qk.collaborations,
    queryFn: () => api.collaborations().then((r) => r.items),
    staleTime: 5_000,
  })
}

export function useEdges(collaborationId: string | null) {
  return useQuery({
    queryKey: qk.edges(collaborationId ?? ''),
    queryFn: () => api.collaborationEdges(collaborationId as string).then((r) => r.items),
    enabled: Boolean(collaborationId),
    staleTime: 5_000,
  })
}

export function useSessionCollaborations(id: string | null) {
  return useQuery({
    queryKey: qk.sessionCollaborations(id ?? ''),
    queryFn: () => api.sessionCollaborations(id as string).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useSessionMemorySpaces(id: string | null) {
  return useQuery({
    queryKey: ['session-memory-spaces', id ?? ''],
    queryFn: async () => {
      const rows: Array<{ title: string; spaceId: string; count: number }> = []
      try {
        const space = await api.ensureMemorySpace({ kind: 'session', owner_id: id })
        const entries = await api.memoryEntries(space.id, { includeDeleted: false, limit: 200 })
        rows.push({
          title: translate(useAppStore.getState().prefs.language, 'topology.node.sessionSpace'),
          spaceId: space.id,
          count: entries.items.length,
        })
      } catch {
        // Session space is created lazily; failures must not break the panel.
      }
      try {
        const spaces = (await api.memorySpaces('workgroup')).items
        for (const space of spaces) {
          if (space.status && space.status !== 'active') continue
          const members = await api.memoryMembers(space.id)
          const isMember = members.items.some(
            (member) => member.session_id === id && !member.removed_at,
          )
          if (!isMember) continue
          const entries = await api.memoryEntries(space.id, { includeDeleted: false, limit: 200 })
          rows.push({
            title: space.name || translate(useAppStore.getState().prefs.language, 'topology.node.workgroupSpace'),
            spaceId: space.id,
            count: entries.items.length,
          })
        }
      } catch {
        // Workgroup listing is optional metadata for the panel.
      }
      try {
        const space = await api.ensureMemorySpace({ kind: 'project' })
        const entries = await api.memoryEntries(space.id, { includeDeleted: false, limit: 200 })
        rows.push({
          title: translate(useAppStore.getState().prefs.language, 'topology.node.projectSpace'),
          spaceId: space.id,
          count: entries.items.length,
        })
      } catch {
        // Project space is always available, but degrade quietly if not.
      }
      return rows
    },
    enabled: Boolean(id),
    staleTime: 10_000,
  })
}

export function useRecoveryActions(deliveryId: string | null) {
  return useQuery({
    queryKey: ['recovery-actions', deliveryId ?? ''],
    queryFn: () => api.recoveryActions(deliveryId as string).then((r) => r.items),
    enabled: Boolean(deliveryId),
    staleTime: 5_000,
  })
}

export function useRecoveryEffects(deliveryId: string | null) {
  return useQuery({
    queryKey: ['recovery-effects', deliveryId ?? ''],
    queryFn: () => api.recoveryEffects(deliveryId as string).then((r) => r.items),
    enabled: Boolean(deliveryId),
    staleTime: 5_000,
  })
}

export function useTasks(filters: { status?: string; sessionId?: string } = {}) {
  const key = `${filters.status ?? ''}|${filters.sessionId ?? ''}`
  return useQuery({
    queryKey: qk.tasks(key),
    queryFn: () => api.tasks(filters).then((r) => r.items),
    staleTime: 4_000,
  })
}

export function useTask(id: string | null) {
  return useQuery({
    queryKey: qk.task(id ?? ''),
    queryFn: () => api.task(id as string),
    enabled: Boolean(id),
    staleTime: 3_000,
  })
}

export function useTaskBudget(id: string | null) {
  return useQuery({
    queryKey: qk.taskBudget(id ?? ''),
    queryFn: () => api.taskBudget(id as string),
    enabled: Boolean(id),
  })
}

export function useExecutionControl(id: string | null) {
  return useQuery({
    queryKey: ['execution-control', id ?? ''],
    queryFn: () => api.executionControl(id as string),
    enabled: Boolean(id),
    staleTime: 3_000,
  })
}

export function useCheckpoints(id: string | null) {
  return useQuery({
    queryKey: ['checkpoints', id ?? ''],
    queryFn: () => api.checkpoints(id as string).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 10_000,
  })
}

export function useBudgetRequests(id: string | null) {
  return useQuery({
    queryKey: ['budget-requests', id ?? ''],
    queryFn: () => api.budgetRequests(id as string).then((r) => r.items),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useGroupSessions(groupId: string | null) {
  return useQuery({
    queryKey: ['group-sessions', groupId ?? ''],
    queryFn: () => api.groupSessions(groupId as string).then((r) => r.items),
    enabled: Boolean(groupId),
    staleTime: 10_000,
  })
}

export function useTaskUsage(id: string | null) {
  return useQuery({
    queryKey: qk.taskUsage(id ?? ''),
    queryFn: () => api.taskUsage(id as string),
    enabled: Boolean(id),
  })
}

export function useTaskSessions(id: string | null) {
  return useQuery({
    queryKey: qk.taskSessions(id ?? ''),
    queryFn: () => api.taskSessions(id as string).then((r) => r.items),
    enabled: Boolean(id),
  })
}

export function useTaskTurns(id: string | null) {
  return useQuery({
    queryKey: qk.taskTurns(id ?? ''),
    queryFn: () => api.taskTurns(id as string).then((r) => r.items),
    enabled: Boolean(id),
  })
}

export function useTaskDeliveries(id: string | null) {
  return useQuery({
    queryKey: qk.taskDeliveries(id ?? ''),
    queryFn: () => api.taskDeliveries(id as string).then((r) => r.items),
    enabled: Boolean(id),
  })
}

export function useTaskPlan(id: string | null) {
  return useQuery({
    queryKey: qk.taskPlan(id ?? ''),
    queryFn: () => api.taskPlan(id as string),
    enabled: Boolean(id),
    staleTime: 2_000,
  })
}

export function useTaskStages(id: string | null) {
  return useQuery({
    queryKey: qk.taskStages(id ?? ''),
    queryFn: () => api.taskStages(id as string),
    enabled: Boolean(id),
    staleTime: 2_000,
  })
}

export function useTaskBudgetEvents(id: string | null) {
  return useQuery({
    queryKey: qk.taskBudgetEvents(id ?? ''),
    queryFn: () => api.taskBudgetEvents(id as string).then((r) => r.items),
    enabled: Boolean(id),
  })
}

export function useRecovery() {
  return useQuery({
    queryKey: qk.recovery,
    queryFn: async () => {
      const [tasks, uncertain] = await Promise.all([
        api.tasksNeedingRecovery(),
        api.uncertainDeliveries(),
      ])
      return { tasks: tasks.items, uncertain: uncertain.items }
    },
    staleTime: 5_000,
  })
}

export function useVerifications() {
  return useQuery({
    queryKey: qk.verifications,
    queryFn: () => api.pendingVerifications().then((r) => r.items),
    staleTime: 5_000,
    // F-07：待核验计数 10s 轮询，避免只靠事件到达才刷新。
    refetchInterval: 10_000,
  })
}

export function useSupervisors() {
  return useQuery({
    queryKey: qk.supervisors,
    queryFn: () => api.supervisors().then((r) => r.items),
    staleTime: 10_000,
  })
}

export function useAllAlerts(limit = 100) {
  return useQuery({
    queryKey: qk.alerts(),
    queryFn: () => api.allAlerts(limit).then((r) => r.items),
    staleTime: 8_000,
  })
}

export function useSupervisorAlerts(supervisorId: string | null) {
  return useQuery({
    queryKey: ['supervisor-alerts', supervisorId ?? ''],
    queryFn: () => api.supervisorAlerts(supervisorId as string).then((r) => r.items),
    enabled: Boolean(supervisorId),
    staleTime: 5_000,
  })
}

export function useDigest(supervisorId: string | null, targetSessionId?: string) {
  return useQuery({
    queryKey: qk.digest(supervisorId ?? '', targetSessionId),
    queryFn: () => api.supervisorDigest(supervisorId as string, targetSessionId),
    enabled: Boolean(supervisorId),
    staleTime: 15_000,
  })
}

export function useMemorySpaces(kind?: string) {
  return useQuery({
    queryKey: qk.memorySpaces(kind),
    queryFn: () => api.memorySpaces(kind).then((r) => r.items),
    staleTime: 8_000,
  })
}

export function useMemoryEntries(spaceId: string | null, query?: string) {
  return useQuery({
    queryKey: qk.memoryEntries(spaceId ?? '', query),
    queryFn: () => api.memoryEntries(spaceId as string, { query, includeDeleted: false }).then((r) => r.items),
    enabled: Boolean(spaceId),
    staleTime: 4_000,
  })
}

export function useMemoryGrants() {
  return useQuery({
    queryKey: qk.memoryGrants,
    queryFn: () => api.memoryGrants({ includeRevoked: true }).then((r) => r.items),
    staleTime: 6_000,
  })
}

export function useMemoryAudit() {
  return useQuery({
    queryKey: qk.memoryAudit,
    queryFn: () => api.memoryAudit({ limit: 200 }).then((r) => r.items),
    staleTime: 10_000,
  })
}

export function useMemorySettings() {
  return useQuery({ queryKey: qk.memorySettings, queryFn: () => api.memorySettings(), staleTime: 15_000 })
}

export function useMemoryFiles() {
  return useQuery({
    queryKey: qk.memoryFiles,
    queryFn: () => api.memoryFiles().then((r) => r.items),
    staleTime: 10_000,
  })
}

export function useMemoryScopes() {
  return useQuery({
    queryKey: qk.memoryScopes,
    queryFn: () => api.memoryScopes().then((r) => r.items),
    staleTime: 60_000,
  })
}

export function useMemoryArchives() {
  return useQuery({
    queryKey: qk.memoryArchives,
    queryFn: () => api.memoryArchives().then((r) => r.items),
    staleTime: 10_000,
  })
}

export function useMemoryArchiveImportTargets() {
  return useQuery({
    queryKey: qk.memoryArchiveImportTargets,
    queryFn: () => api.memoryArchiveImportTargets().then((r) => r.items),
    staleTime: 10_000,
  })
}

export function useMemoryMembers(spaceId: string | null) {
  return useQuery({
    queryKey: qk.memoryMembers(spaceId ?? ''),
    queryFn: () => api.memoryMembers(spaceId as string).then((r) => r.items),
    enabled: Boolean(spaceId),
    staleTime: 8_000,
  })
}

export function useModels(enabledOnly = false) {
  return useQuery({
    queryKey: qk.models(enabledOnly),
    queryFn: () => api.models(enabledOnly).then((r) => r.items),
    staleTime: 15_000,
  })
}

export function useApiModels() {
  return useQuery({
    queryKey: qk.apiModels,
    queryFn: () => api.apiModels(true).then((r) => r.items),
    staleTime: 15_000,
  })
}

export function useAgents(includeArchived = false) {
  return useQuery({
    queryKey: qk.agents(includeArchived),
    queryFn: () => api.agents(includeArchived).then((r) => r.items),
    staleTime: 15_000,
  })
}

export function useCodexAccounts() {
  return useQuery({
    queryKey: qk.codexAccounts,
    queryFn: () => api.codexAccounts(undefined, false).then((r) => r as unknown as Record<string, unknown>),
    staleTime: 30_000,
  })
}

export function useWebAccounts() {
  return useQuery({
    queryKey: qk.webAccounts,
    queryFn: () => api.webAccounts().then((r) => r.items),
    staleTime: 15_000,
  })
}

export function useSettings() {
  return useQuery({ queryKey: qk.settings, queryFn: () => api.settings(), staleTime: 30_000 })
}

export function useGuardSettings() {
  return useQuery({ queryKey: qk.guardSettings, queryFn: () => api.guardSettings(), staleTime: 30_000 })
}

export function useGuardEvents(sessionId?: string) {
  return useQuery({
    queryKey: qk.guardEvents(sessionId),
    queryFn: () => api.guardEvents({ sessionId, limit: 100 }).then((r) => r.items),
    staleTime: 10_000,
  })
}

export function useHarnessTools() {
  return useQuery({ queryKey: qk.harnessTools, queryFn: () => api.harnessTools(), staleTime: 60_000 })
}

export function useContextManagerSettings() {
  return useQuery({
    queryKey: qk.contextManagerSettings,
    queryFn: () => api.contextManagerSettings(),
    staleTime: 10_000,
  })
}

export function useSessionDetail(id: string | null) {
  return useQuery({
    queryKey: qk.session(id ?? ''),
    queryFn: () => api.session(id as string),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useSessionPermissions(id: string | null) {
  return useQuery({
    queryKey: qk.permissions(id ?? ''),
    queryFn: () => api.sessionPermissions(id as string),
    enabled: Boolean(id),
    staleTime: 5_000,
  })
}

export function useSystemInfo(enabled = true) {
  return useQuery({
    queryKey: qk.systemInfo,
    queryFn: () => api.systemInfo(),
    enabled,
    refetchInterval: enabled ? 5_000 : false,
  })
}

export function useSystemStats(enabled = true) {
  return useQuery({
    queryKey: qk.systemStats,
    queryFn: () => api.systemStats(),
    enabled,
    refetchInterval: enabled ? 5_000 : false,
  })
}

export function useCrashLogs(enabled = true) {
  return useQuery({
    queryKey: qk.crash,
    queryFn: () => api.crashLogs().then((r) => r.items),
    enabled,
    refetchInterval: enabled ? 10_000 : false,
  })
}

export function useLogTail(category: string, enabled = true, limit = 200) {
  return useQuery({
    queryKey: qk.logs(category),
    queryFn: () => api.logs(category, limit).then((r) => r.items),
    enabled,
    refetchInterval: enabled ? 5_000 : false,
  })
}

export function useTraceLogs(traceId: string | null, enabled = true) {
  return useQuery({
    queryKey: qk.trace(traceId ?? ''),
    queryFn: () => api.traceLogs(traceId as string),
    enabled: enabled && Boolean(traceId),
    staleTime: 5_000,
  })
}
