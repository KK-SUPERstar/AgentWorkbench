import { http } from './client'
import type {
  AgentProfile,
  BudgetRequest,
  CollabEdge,
  Collaboration,
  ContextManagerSettings,
  Delivery,
  ExecutionCheckpoint,
  ExecutionControlStatus,
  FsListing,
  Group,
  GroupProgress,
  GroupSession,
  HealthInfo,
  Json,
  MemberIntent,
  MemoryEntry,
  MemoryGrant,
  PermissionGrant,
  PermissionRequest,
  MemorySpace,
  Message,
  ModelConfig,
  ProbeResult,
  PushGateInfo,
  RuntimeMetrics,
  Session,
  SessionContext,
  StageSync,
  Subscription,
  Supervisor,
  SupervisorAlert,
  Task,
  TaskBudgetSnapshot,
  TaskPlan,
  TaskRepoMapping,
  ToolCall,
  TurnError,
  UnifiedMessage,
  UsageSummary,
} from './types'

function items<T>(payload: unknown): T[] {
  if (Array.isArray(payload)) return payload as T[]
  if (payload && typeof payload === 'object' && Array.isArray((payload as Json).items)) {
    return (payload as { items: T[] }).items
  }
  return []
}

function unwrap<T>(payload: unknown): T {
  return (payload ?? {}) as T
}

export const api = {
  // ---- system -----------------------------------------------------------
  health: () => http.get<HealthInfo>('/system/health', undefined, 5000),
  systemInfo: () => http.get<Json>('/system/info'),
  systemStats: () => http.get<Json>('/system/stats'),
  systemMetrics: () => http.get<RuntimeMetrics>('/system/metrics'),
  crashLogs: () => http.get<{ items: Json[] }>('/system/crash'),
  logs: (category: string, limit = 200) =>
    http.get<{ category: string; items: Json[] }>(`/system/logs/${category}`, { limit }),
  traceLogs: (traceId: string, limit = 200) =>
    http.get<{ trace_id: string; items: Json[]; by_category: Json }>(
      `/system/logs/trace/${encodeURIComponent(traceId)}`,
      { limit },
    ),
  shutdown: () => http.post('/system/shutdown', undefined, undefined, 3000),

  // ---- filesystem (web picker, read-only dirs) --------------------------
  fsRoots: () => http.get<FsListing>('/system/fs/roots'),
  fsList: (path?: string) => http.get<FsListing>('/system/fs/dirs', path ? { path } : undefined),

  // ---- sessions ---------------------------------------------------------
  sessions: (includeArchived = false, search = '') =>
    http.get<{ items: Session[] }>('/sessions', { include_archived: includeArchived, search }),
  session: (id: string) => http.get<Session>(`/sessions/${id}`),
  createSession: (body: Json) => http.post<Session>('/sessions', body),
  updateSession: (id: string, body: Json) => http.patch<Session>(`/sessions/${id}`, body),
  archiveSession: (id: string) => http.post(`/sessions/${id}/archive`),
  unarchiveSession: (id: string, restoreSubscriptions = false) =>
    http.post(`/sessions/${id}/unarchive`, undefined, { restore_subscriptions: restoreSubscriptions }),
  deleteSession: (id: string, memoryMode = 'keep') =>
    http.del(`/sessions/${id}`, { memory_mode: memoryMode }),
  sessionWorkspace: (id: string, workspacePath: string | null, reason?: string) =>
    http.post<Session>(`/sessions/${id}/workspace`, { workspace_path: workspacePath, reason }),
  sessionPermissions: (id: string) =>
    http.get<{ permissions: Record<string, boolean>; grants: Json[] }>(`/sessions/${id}/permissions`),
  grantPermission: (id: string, permission: string) =>
    http.post<Session>(`/sessions/${id}/permissions`, { permission }),
  revokePermission: (id: string, permission: string) =>
    http.del<Session>(`/sessions/${id}/permissions/${encodeURIComponent(permission)}`),

  // ---- permission requests / approval queue (Phase 1a/1b) ----------------
  createPermissionRequest: (body: {
    requester_session_id: string
    permission: string
    reason: string
    scope?: { paths: string[] } | null
    evidence?: Json
  }) => http.post<Json>('/permissions/requests', body),
  permissionRequests: (status = 'pending,escalated') =>
    http.get<{ items: PermissionRequest[] }>('/permissions/requests', { status }),
  approvePermissionRequest: (id: string, reason = '') =>
    http.post<Json>(`/permissions/requests/${id}/approve`, { reason }),
  denyPermissionRequest: (id: string, reason = '') =>
    http.post<Json>(`/permissions/requests/${id}/deny`, { reason }),
  escalatePermissionRequest: (id: string, reason: string) =>
    http.post<Json>(`/permissions/requests/${id}/escalate`, { reason }),
  permissionGrants: (sessionId?: string) =>
    http.get<{ items: PermissionGrant[] }>(
      '/permissions/grants',
      sessionId ? { session_id: sessionId } : undefined,
    ),
  revokePermissionGrant: (id: string, reason = '') =>
    http.post<Json>(`/permissions/grants/${id}/revoke`, { reason }),
  sendMessage: (id: string, text: string, canvasRefs?: { canvas_id: string; node_id: string; canvas_revision: number; generation_id: string | null }[]) =>
    http.post(`/sessions/${id}/messages`, {
      text,
      canvas_refs: canvasRefs,
    }),
  stopSession: (id: string) => http.post<{ accepted: boolean }>(`/sessions/${id}/stop`),
  retryTurn: (id: string, turnId?: string | null) =>
    http.post(`/sessions/${id}/retry`, undefined, turnId ? { turn_id: turnId } : undefined),
  continueTurn: (id: string) => http.post(`/sessions/${id}/continue`),
  sessionContext: (id: string) => http.get<SessionContext>(`/sessions/${id}/context`),
  sessionMetrics: (id: string) => http.get<Json>(`/sessions/${id}/metrics`),
  sessionMessages: (id: string, opts: { limit?: number; before?: string; tail?: boolean } = {}) =>
    http.get<{ items: Message[]; total: number; has_more: boolean }>(`/sessions/${id}/messages`, {
      limit: opts.limit ?? 120,
      before: opts.before,
      tail: opts.tail,
    }),
  sessionEvents: (id: string, kind?: string, limit = 200) =>
    http.get<{ items: Json[] }>(`/sessions/${id}/events`, { kind, limit }),
  sessionPending: (id: string) => http.get<{ pending: number }>(`/sessions/${id}/pending`),
  sessionErrors: (id: string, limit = 50) =>
    http.get<{ items: TurnError[]; latest: TurnError | null }>(`/sessions/${id}/errors`, { limit }),
  sessionToolCalls: (id: string) => http.get<{ items: ToolCall[] }>(`/sessions/${id}/tool-calls`),
  sessionSignals: (id: string) => http.get<{ items: Json[] }>(`/sessions/${id}/signals`),
  // ---- canvas（会话右侧代码图谱/业务思维导图，规格 §8）--------------------
  canvasIndex: (id: string) => http.get<Json>(`/sessions/${id}/canvas/index`),
  canvasRequestIndex: (id: string, force = false) =>
    http.post<Json>(`/sessions/${id}/canvas/index`, {
      request_id: `ui-index-${Date.now()}`,
      force,
    }),
  canvasExpand: (id: string, docId: string, nodeId: string, depth = 1, limit = 60) =>
    http.post<Json>(`/sessions/${id}/canvas/documents/${docId}/expand`, {
      node_id: nodeId, depth, limit,
    }),
  canvasSearch: (id: string, q: string, limit = 20) =>
    http.get<Json>(`/sessions/${id}/canvas/search`, { q, limit }),
  canvasRelations: (id: string, docId: string, nodeId: string, mode = 'callers', depth = 1, limit = 50) =>
    http.get<Json>(`/sessions/${id}/canvas/documents/${docId}/relations`, {
      node_id: nodeId, mode, depth, limit,
    }),
  canvasDocuments: (id: string) => http.get<{ items: Json[] }>(`/sessions/${id}/canvas/documents`),
  canvasCreateDocument: (id: string, body: Json) =>
    http.post<Json>(`/sessions/${id}/canvas/documents`, body),
  canvasDocument: (id: string, docId: string) =>
    http.get<Json>(`/sessions/${id}/canvas/documents/${docId}`),
  canvasPatchDocument: (id: string, docId: string, body: Json) =>
    http.patch<Json>(`/sessions/${id}/canvas/documents/${docId}`, body),
  canvasPatchView: (id: string, docId: string, body: Json) =>
    http.patch<Json>(`/sessions/${id}/canvas/documents/${docId}/view`, body),
  canvasDeleteDocument: (id: string, docId: string) =>
    http.del<Json>(`/sessions/${id}/canvas/documents/${docId}`),
  canvasSource: (id: string, docId: string, nodeId: string) =>
    http.get<{ path: string; lines: string[]; generation_id: string | null }>(
      `/sessions/${id}/canvas/documents/${docId}/source/${nodeId}`,
    ),
  sessionCollaborations: (id: string) =>
    http.get<{ items: Collaboration[] }>(`/sessions/${id}/collaborations`),

  // ---- unified messaging ------------------------------------------------
  conversationMessages: (conversationId: string, opts: { limit?: number; before?: number } = {}) =>
    http.get<{ items: UnifiedMessage[]; has_more: boolean; next_before?: number | null }>(
      `/conversations/${conversationId}/messages`,
      { limit: opts.limit ?? 60, before: opts.before },
    ),
  sendConversationMessage: (
    conversationId: string,
    body: { content: string; sender_session_id?: string; client_message_id?: string; mentions?: string[]; mode?: string },
  ) => http.post<{ message: UnifiedMessage; deliveries?: Delivery[] }>(`/conversations/${conversationId}/messages`, body),
  messageDetail: (messageId: string) =>
    http.get<{ message: UnifiedMessage | Message; deliveries: Delivery[] }>(`/messages/${messageId}`),
  messageDeliveries: (messageId: string) => http.get<{ items: Delivery[] }>(`/messages/${messageId}/deliveries`),
  retryMessage: (messageId: string) => http.post(`/messages/${messageId}/retry`),

  // ---- groups -----------------------------------------------------------
  groups: (status?: string) => http.get<{ items: Group[] }>('/groups', { status }),
  group: (id: string) => http.get<Group>(`/groups/${id}`),
  createGroup: (body: Json) =>
    http.post<Group | { group: Group; group_session?: Json; members?: Json }>('/groups', body),
  updateGroup: (id: string, body: Json) => http.patch<Group>(`/groups/${id}`, body),
  archiveGroup: (id: string) => http.post(`/groups/${id}/archive`),
  deleteGroup: (id: string) => http.del(`/groups/${id}`),
  addGroupMember: (id: string, sessionId: string, role = 'speaker') =>
    http.post<Group>(`/groups/${id}/members`, { session_id: sessionId, role }),
  removeGroupMember: (id: string, sessionId: string) => http.del(`/groups/${id}/members/${sessionId}`),
  reorderGroup: (id: string, ordered: string[]) =>
    http.post<Group>(`/groups/${id}/speak-order`, { ordered_session_ids: ordered }),
  groupWorkspace: (
    id: string,
    path: string | null,
    repo?: { repo_root?: string | null; repo_required?: boolean },
  ) => http.post<Group>(`/groups/${id}/workspace`, {
    workspace_path: path,
    ...(repo?.repo_root !== undefined ? { repo_root: repo.repo_root } : {}),
    ...(repo?.repo_required !== undefined ? { repo_required: repo.repo_required } : {}),
  }),
  // 26：群组范围内人工定义成员工具执行能力（可放大、仅群组内生效）
  setMemberPolicy: (
    id: string,
    sessionId: string,
    body: { permissions?: Record<string, boolean>; allow?: string[]; deny?: string[]; stage_roles?: Record<string, unknown>; expires_at?: string },
  ) => http.patch<Json>(`/groups/${id}/members/${sessionId}/policy`, body),
  // 26：群组人工定义的成员分工（群组目标之外，每成员各自的职责/交付物）
  setMemberIntents: (id: string, intents: Record<string, string | MemberIntent>) =>
    http.put<{ group_id: string; member_intents: Record<string, string | MemberIntent> }>(`/groups/${id}/member-intents`, { intents }),
  groupMessages: (id: string, limit = 500) =>
    http.get<{ items: Json[] }>(`/groups/${id}/messages`, { limit }),
  sendGroupMessage: (
    id: string,
    body: { sender_session_id: string; text: string; mention_session_ids?: string[]; mode?: string; client_message_id?: string },
  ) => http.post<Json>(`/groups/${id}/messages`, body),
  startGroup: (id: string) => http.post<Json>(`/groups/${id}/start`),
  pauseGroup: (id: string) => http.post(`/groups/${id}/pause`),
  resumeGroup: (id: string) => http.post(`/groups/${id}/resume`),
  stopGroup: (id: string, reason?: string) => http.post(`/groups/${id}/stop`, undefined, reason ? { reason } : undefined),
  groupProgress: (id: string) => http.get<GroupProgress>(`/groups/${id}/progress`),

  // ---- collaborations & subscriptions ----------------------------------
  collaborations: (sessionId?: string) => http.get<{ items: Collaboration[] }>('/collaborations', { session_id: sessionId }),
  collaborationEdges: (id: string) => http.get<{ items: CollabEdge[] }>(`/collaborations/${id}/edges`),
  startCollaboration: (body: Json) => http.post<Collaboration>('/collaborations', body),
  pauseCollaboration: (id: string) => http.post(`/collaborations/${id}/pause`),
  resumeCollaboration: (id: string) => http.post(`/collaborations/${id}/resume`),
  stopCollaboration: (id: string, reason?: string) =>
    http.post(`/collaborations/${id}/stop`, undefined, reason ? { reason } : undefined),
  finishCollaboration: (id: string, reason = '') =>
    http.post<Json>(`/collaborations/${id}/finish`, undefined, { reason }),
  subscriptions: (sessionId: string) => http.get<{ items: Subscription[] }>(`/sessions/${sessionId}/subscriptions`),
  createSubscription: (sessionId: string, body: Json) =>
    http.post<Subscription>(`/sessions/${sessionId}/subscriptions`, body),
  setSubscriptionEnabled: (id: string, enabled: boolean) =>
    http.patch(`/subscriptions/${id}`, { enabled }),
  deleteSubscription: (id: string) => http.del(`/subscriptions/${id}`),
  subscriptionStatus: (sessionId: string) => http.get<Json>(`/sessions/${sessionId}/subscriptions/status`),
  subscriptionInbox: (sessionId: string, limit = 100) =>
    http.get<{ items: Json[] }>(`/sessions/${sessionId}/inbox`, { limit }),

  // ---- tasks / recovery / verification ---------------------------------
  tasks: (opts: { status?: string; sessionId?: string } = {}) =>
    http.get<{ items: Task[] }>('/tasks', { status: opts.status, session_id: opts.sessionId }),
  task: (id: string) => http.get<Task>(`/tasks/${id}`),
  createTask: (body: Json) => http.post<Task>('/tasks', body),
  taskSessions: (id: string) => http.get<{ items: string[] }>(`/tasks/${id}/sessions`),
  taskUsage: (id: string) => http.get<UsageSummary & Json>(`/tasks/${id}/usage`),
  taskTurns: (id: string) => http.get<{ items: Json[] }>(`/tasks/${id}/turns`),
  taskDeliveries: (id: string) => http.get<{ items: Json[] }>(`/tasks/${id}/deliveries`),
  taskBudgetEvents: (id: string) => http.get<{ items: Json[] }>(`/tasks/${id}/budget-events`),
  taskPlan: (id: string) => http.get<TaskPlan>(`/tasks/${id}/plan`),
  setTaskPlanBaseline: (id: string, body: Json) =>
    http.put<TaskPlan>(`/tasks/${id}/plan/baseline`, body),
  decideTaskPlanBaseline: (id: string, body: { decision: string; reason?: string }) =>
    http.post<TaskPlan>(`/tasks/${id}/plan/baseline/decision`, body),
  setTaskPlanSettings: (id: string, body: {
    auto_approve_agent_plan?: boolean
    approval_policy?: string
    approver_session_id?: string
    requires_human_approval?: string[]
  }) =>
    http.put<TaskPlan>(`/tasks/${id}/plan/settings`, body),
  lockTaskPlan: (id: string, body: { locked: boolean; item_id?: string | null }) =>
    http.post<TaskPlan>(`/tasks/${id}/plan/lock`, body),
  decideTaskPlanProposal: (id: string, itemId: string, body: { decision: string; reason?: string }) =>
    http.post<TaskPlan>(`/tasks/${id}/plan/proposals/${itemId}/decision`, body),
  taskStages: (id: string) => http.get<StageSync>(`/tasks/${id}/stages`),
  setTaskStages: (id: string, body: Json) =>
    http.put<StageSync & Json>(`/tasks/${id}/stages`, body),
  submitTaskStageArtifact: (id: string, stageId: string, body: Json) =>
    http.post<StageSync & Json>(`/tasks/${id}/stages/${stageId}/artifact`, body),
  decideTaskStage: (id: string, stageId: string, body: Json) =>
    http.post<StageSync & Json>(`/tasks/${id}/stages/${stageId}/decision`, body),
  resumeTaskStage: (id: string, stageId: string, body: Json = {}) =>
    http.post<StageSync & Json>(`/tasks/${id}/stages/${stageId}/resume`, body),
  taskRepo: (id: string) => http.get<PushGateInfo & TaskRepoMapping>(`/tasks/${id}/repo`),
  setTaskRepo: (id: string, body: Json) =>
    http.put<PushGateInfo & TaskRepoMapping & { stage_sync?: StageSync }>(`/tasks/${id}/repo`, body),
  pushTaskGate: (id: string) =>
    http.post<StageSync & Json>(`/tasks/${id}/push`),
  revertTaskPush: (id: string, body: { commit: string; reason: string }) =>
    http.post<StageSync & Json>(`/tasks/${id}/revert`, body),
  pauseTask: (id: string) => http.post<Task>(`/tasks/${id}/pause`),
  resumeTask: (id: string, budgetAction?: string | null, budgetPercent = 50) =>
    http.post<Task>(`/tasks/${id}/resume`, { budget_action: budgetAction, budget_percent: budgetPercent }),
  cancelContext: (contextId: string) =>
    http.post<{ ok: boolean; accepted: boolean }>(`/contexts/${contextId}/cancel`),
  cancelTask: (id: string) => http.post<Task>(`/tasks/${id}/cancel`),
  tasksNeedingRecovery: () => http.get<{ items: Json[] }>('/tasks-recovery'),
  uncertainDeliveries: () => http.get<{ items: Json[] }>('/recovery/uncertain'),
  recoveryActions: (deliveryId: string) => http.get<{ items: Json[] }>(`/recovery/${deliveryId}/actions`),
  recoveryEffects: (deliveryId: string) => http.get<{ items: Json[] }>(`/recovery/${deliveryId}/effects`),
  resolveDelivery: (deliveryId: string, action: string, note?: string, force = false) =>
    http.post<Json>(`/recovery/${deliveryId}/resolve`, { action, note, force }),
  pendingVerifications: () => http.get<{ items: Json[] }>('/verifications/pending'),
  resolveVerification: (turnId: string, status: string, note?: string) =>
    http.post(`/verifications/${turnId}/resolve`, { status, note }),

  // ---- supervisors ------------------------------------------------------
  supervisors: () => http.get<{ items: Supervisor[] }>('/supervisors'),
  createSupervisor: (body: Json) => http.post<Supervisor>('/supervisors', body),
  updateSupervisor: (id: string, body: Json) => http.patch<Supervisor>(`/supervisors/${id}`, body),
  deleteSupervisor: (id: string) => http.del(`/supervisors/${id}`),
  supervisorAlerts: (id: string, limit = 100) => http.get<{ items: SupervisorAlert[] }>(`/supervisors/${id}/alerts`, { limit }),
  supervisorDigest: (id: string, targetSessionId?: string) =>
    http.get<{ digest: string }>(`/supervisors/${id}/digest`, { target_session_id: targetSessionId }),
  allAlerts: (limit = 100) => http.get<{ items: SupervisorAlert[] }>('/supervisors/alerts/all', { limit }),
  supervisorForSession: (sessionId: string) =>
    http.get<{ supervisor: Supervisor | null; is_supervisor: boolean }>(`/supervisors/sessions/${sessionId}/supervisor`),
  askSupervisor: (sessionId: string, question: string, targetSessionId?: string) =>
    http.post(`/supervisors/sessions/${sessionId}/supervisor/question`, {
      question,
      target_session_id: targetSessionId,
    }),

  // ---- memory -----------------------------------------------------------
  memorySpaces: (kind?: string) => http.get<{ items: MemorySpace[] }>('/memory/spaces', { kind }),
  ensureMemorySpace: (body: Json) => http.post<MemorySpace>('/memory/spaces', body),
  memorySpace: (id: string) => http.get<MemorySpace>(`/memory/spaces/${id}`),
  archiveMemorySpace: (id: string) => http.post(`/memory/spaces/${id}/archive`),
  memoryEntries: (spaceId: string, opts: { query?: string; kind?: string; includeDeleted?: boolean; limit?: number; offset?: number } = {}) =>
    http.get<{ items: MemoryEntry[]; total: number }>('/memory/entries', {
      space_id: spaceId,
      query: opts.query,
      kind: opts.kind,
      include_deleted: opts.includeDeleted ?? true,
      limit: opts.limit ?? 200,
      offset: opts.offset ?? 0,
    }),
  memoryEntry: (id: string) => http.get<MemoryEntry>(`/memory/entries/${id}`),
  upsertMemoryEntry: (body: Json) => http.post<MemoryEntry>('/memory/entries', body),
  deleteMemoryEntry: (id: string, hard = false) => http.del(`/memory/entries/${id}`, { hard }),
  restoreMemoryEntry: (id: string) => http.post<MemoryEntry>(`/memory/entries/${id}/restore`),
  searchMemory: (q: string, spaceKind?: string) => http.get<{ items: Json[] }>('/memory/search', { q, space_kind: spaceKind }),
  memoryGrants: (opts: { sessionId?: string; spaceId?: string; includeRevoked?: boolean } = {}) =>
    http.get<{ items: MemoryGrant[] }>('/memory/grants', {
      session_id: opts.sessionId,
      space_id: opts.spaceId,
      include_revoked: opts.includeRevoked ?? true,
    }),
  grantMemory: (body: Json) => http.post<MemoryGrant>('/memory/grants', body),
  revokeMemoryGrant: (id: string) => http.del<{ affected: number }>(`/memory/grants/${id}`),
  pruneMemoryGrants: () => http.post<{ affected: number }>('/memory/grants/prune'),
  memoryAudit: (opts: { sessionId?: string; spaceId?: string; action?: string; limit?: number; offset?: number } = {}) =>
    http.get<{ items: Json[]; total: number }>('/memory/audit', {
      session_id: opts.sessionId,
      space_id: opts.spaceId,
      action: opts.action,
      limit: opts.limit ?? 200,
      offset: opts.offset ?? 0,
    }),
  inheritMemory: (spaceId: string, body: Json) => http.post<Json>(`/memory/spaces/${spaceId}/inherit`, body),
  memoryMembers: (spaceId: string) => http.get<{ items: Json[] }>(`/memory/spaces/${spaceId}/members`),
  addMemoryMember: (spaceId: string, sessionId: string, role = 'member') =>
    http.post(`/memory/spaces/${spaceId}/members`, { session_id: sessionId, role }),
  removeMemoryMember: (spaceId: string, sessionId: string) =>
    http.del(`/memory/spaces/${spaceId}/members/${sessionId}`),
  memorySettings: () => http.get<Json>('/memory/settings'),
  updateMemorySettings: (body: Json) => http.patch<Json>('/memory/settings', body),
  memoryArchives: () => http.get<{ items: Json[] }>('/memory/archives'),
  memoryArchiveImportTargets: () => http.get<{ items: Json[] }>('/memory/archives/import-targets'),
  importMemoryArchive: (sessionId: string, targetScope: string) =>
    http.post(`/memory/archives/${sessionId}/import`, { target_scope: targetScope }),
  purgeMemoryArchive: (sessionId: string) => http.del(`/memory/archives/${sessionId}`),
  memoryFiles: (scopePrefix?: string) => http.get<{ items: Json[] }>('/memory/files', { scope_prefix: scopePrefix }),
  readMemoryFile: (scope: string, name = 'MEMORY.md') =>
    http.get<{ scope: string; name: string; content: string }>(`/memory/files/${encodeURIComponent(scope)}`, { name }),
  writeMemoryFile: (scope: string, content: string, name = 'MEMORY.md') =>
    http.put(`/memory/files/${encodeURIComponent(scope)}`, { content, name }),
  deleteMemoryFile: (scope: string, name = 'MEMORY.md') =>
    http.del(`/memory/files/${encodeURIComponent(scope)}`, { name }),
  memoryScopes: () => http.get<{ items: { scope: string; label: string }[] }>('/memory/scopes'),

  // ---- models / agents / accounts --------------------------------------
  models: (enabledOnly = false) => http.get<{ items: ModelConfig[] }>('/models', { enabled_only: enabledOnly }),
  apiModels: (enabledOnly = true) => http.get<{ items: ModelConfig[] }>('/models/api', { enabled_only: enabledOnly }),
  model: (id: string) => http.get<ModelConfig>(`/models/${id}`),
  saveModel: (body: Json) => http.post<ModelConfig>('/models', body),
  updateModel: (id: string, body: Json) => http.put<ModelConfig>(`/models/${id}`, body),
  deleteModel: (id: string) => http.del(`/models/${id}`),
  probeModel: (body: Json) => http.post<ProbeResult>('/models/probe', body, undefined, 90_000),
  ensureCodexModel: () => http.post<ModelConfig>('/models/ensure/codex'),
  ensureWebModel: () => http.post<ModelConfig>('/models/ensure/web'),
  agents: (includeArchived = false, search = '') =>
    http.get<{ items: AgentProfile[] }>('/agents', { include_archived: includeArchived, search }),
  agent: (id: string) => http.get<AgentProfile>(`/agents/${id}`),
  createAgent: (body: Json) => http.post<AgentProfile>('/agents', body),
  updateAgent: (id: string, body: Json) => http.patch<AgentProfile>(`/agents/${id}`, body),
  archiveAgent: (id: string) => http.post(`/agents/${id}/archive`),
  unarchiveAgent: (id: string) => http.post(`/agents/${id}/unarchive`),
  deleteAgent: (id: string) => http.del(`/agents/${id}`),
  webAccounts: () => http.get<{ items: Json[] }>('/web-accounts'),
  createWebAccount: (body: Json) => http.post<Json>('/web-accounts', body),
  deleteWebAccount: (id: string) => http.del(`/web-accounts/${id}`),
  webAccountBusy: (id: string) => http.get<{ busy: boolean }>(`/web-accounts/${id}/busy`),
  codexAccounts: (homeMode?: string, withStatus = true) =>
    http.get<Json>('/codex/accounts', { home_mode: homeMode, with_status: withStatus }, 60_000),
  codexLogin: (homeMode = 'shared', deviceCode = false) =>
    http.post<{ ok: boolean; login_id: string; raw: Json }>('/codex/accounts/login', undefined, {
      home_mode: homeMode,
      device_code: deviceCode,
    }),
  codexLoginWait: (loginId: string, timeout = 120) =>
    http.get<Json>(`/codex/accounts/login/${loginId}`, { timeout }, (timeout + 10) * 1000),
  codexLogout: (homeMode = 'shared') => http.post<Json>('/codex/accounts/logout', undefined, { home_mode: homeMode }),

  // ---- settings / harness ----------------------------------------------
  settings: () => http.get<Json>('/settings'),
  setting: (key: string) => http.get<{ key: string; value: unknown }>(`/settings/${key}`),
  setSetting: (key: string, value: string) => http.put(`/settings/${key}`, { value }),
  harnessBudget: (scopeKind: string, scopeId: string) => http.get<Json>(`/harness/budget/${scopeKind}/${scopeId}`),
  harnessUsage: (scopeKind: string, scopeId: string) => http.get<Json>(`/harness/usage/${scopeKind}/${scopeId}`),
  guardEvents: (opts: { sessionId?: string; turnId?: string; limit?: number } = {}) =>
    http.get<{ items: Json[] }>('/harness/guard/events', {
      session_id: opts.sessionId,
      turn_id: opts.turnId,
      limit: opts.limit ?? 200,
    }),
  guardSettings: () => http.get<Json>('/harness/guard/settings'),
  updateGuardSettings: (body: Json) => http.patch<Json>('/harness/guard/settings', body),
  harnessSettings: (engine: string) => http.get<Json>(`/harness/settings/${engine}`),
  setHarnessSetting: (engine: string, key: string, value: unknown) =>
    http.put(`/harness/settings/${engine}`, { key, value }),
  harnessTools: () => http.get<Json>('/harness/tools'),
  harnessIndex: (sessionId: string) => http.get<Json>(`/harness/index/${sessionId}`),
  contextManagerSettings: () => http.get<ContextManagerSettings>('/harness/context-manager/settings'),
  updateContextManagerSettings: (body: Partial<ContextManagerSettings>) =>
    http.put<ContextManagerSettings>('/harness/context-manager/settings', body),

  // ---- Execution Control Plane (H4) ----
  taskBudget: (id: string) => http.get<TaskBudgetSnapshot>(`/tasks/${id}/budget`),
  executionControl: (id: string) => http.get<ExecutionControlStatus>(`/tasks/${id}/execution-control`),
  checkpoints: (id: string) => http.get<{ items: ExecutionCheckpoint[] }>(`/tasks/${id}/checkpoints`),
  budgetRequests: (id: string) => http.get<{ items: BudgetRequest[] }>(`/tasks/${id}/budget-requests`),
  createBudgetRequest: (id: string, body: { requested_budget: Record<string, number>; evidence_refs: string[]; reason: string }) =>
    http.post<BudgetRequest>(`/tasks/${id}/budget-requests`, body),
  approveBudgetRequest: (id: string, rid: string, body: { approved_budget: Record<string, number>; reason: string }) =>
    http.post<BudgetRequest>(`/tasks/${id}/budget-requests/${rid}/approve`, body),
  rejectBudgetRequest: (id: string, rid: string, body: { reason: string }) =>
    http.post<BudgetRequest>(`/tasks/${id}/budget-requests/${rid}/reject`, body),
  resumeTaskControl: (id: string, body: { resume_reason?: string; checkpoint_id?: string }) =>
    http.post<ExecutionControlStatus>(`/tasks/${id}/resume`, body),
  groupSessions: (groupId: string) =>
    http.get<{ items: GroupSession[] }>(`/groups/${groupId}/sessions`),
}

export { items, unwrap }
