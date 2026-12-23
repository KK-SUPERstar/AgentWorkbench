export type Json = Record<string, unknown>

export interface Session {
  id: string
  name: string
  status: string
  context_kind?: 'direct' | 'task' | 'group_member' | string
  adapter_type: string
  workspace_path?: string | null
  model_snapshot?: { display_name?: string; model_id?: string } | null
  model_config_id?: string | null
  agent_id?: string | null
  permissions?: Record<string, boolean>
  memory_enabled?: boolean
  memory_scope?: string
  archived?: boolean
  session_overrides?: Json
  tool_policy?: Json | null
  system_prompt?: string
  web_account_id?: string | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface PermissionScope {
  paths: string[]
  workspace_path?: string
  [key: string]: unknown
}

export interface PermissionRequest {
  id: string
  requester_session_id: string
  permission: string
  scope?: PermissionScope | null
  scope_json?: PermissionScope | null
  risk_tier?: string
  reason?: string
  evidence_json?: unknown
  status: string
  requested_at?: string
  expires_at?: string | null
  decided_at?: string | null
  decided_by?: string | null
  decided_by_session_id?: string | null
  decision_reason?: string | null
  grant_id?: string | null
  [key: string]: unknown
}

export interface PermissionGrant {
  id: string
  session_id: string
  permission: string
  granted_by?: string | null
  reason?: string | null
  scope?: PermissionScope | null
  scope_json?: PermissionScope | null
  risk_tier?: string
  legacy_broad_grant?: boolean | number
  source_request_id?: string | null
  approver_session_id?: string | null
  grant_event_id?: string | null
  granted_at?: string
  expires_at?: string | null
  revoked_at?: string | null
  expired?: boolean
  [key: string]: unknown
}

export interface ModelConfig {
  id: string
  display_name: string
  provider: string
  base_url?: string
  model_id: string
  context_limit?: number
  max_output?: number
  timeout_s?: number
  params?: Json
  capabilities?: Json
  enabled: boolean
  [key: string]: unknown
}

export interface AgentProfile {
  id: string
  name: string
  model_config_id?: string
  role?: string
  description?: string
  system_prompt?: string
  avatar?: string
  skill_ids?: string[]
  default_budget_policy?: Json
  tool_policy?: Json | null
  permissions?: Record<string, boolean> | null
  default_workspace?: string | null
  adapter_type?: string
  memory_scope?: string
  execution_mode?: 'agent' | 'chat_reviewer'
  reviewer_slot?: '' | 'reviewer_a' | 'reviewer_b'
  archived?: boolean
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface Message {
  id: string
  role: string
  kind?: string
  content: string
  turn_id?: string | null
  created_at?: string | null
  metadata?: Json
  [key: string]: unknown
}

export interface UnifiedMessage {
  message_id: string
  conversation_id: string
  conversation_type?: 'direct' | 'group' | string
  sequence?: number
  sender_id?: string | null
  sender_type?: 'user' | 'agent' | string | null
  content?: string
  source_session_id?: string | null
  source_turn_id?: string | null
  delivery_id?: string | null
  target_session_id?: string | null
  causation_id?: string | null
  client_message_id?: string | null
  status?: string
  metadata?: Json
  created_at?: string | null
  occurred_at?: string | null
  [key: string]: unknown
}

export interface Delivery {
  delivery_id: string
  message_id?: string | null
  target_session_id: string
  sender_session_id?: string | null
  status: string
  stage?: string
  attempts?: number
  last_error?: string | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface ToolCall {
  id?: string
  call_id: string
  tool_name: string
  status: string
  args?: Json
  stdout?: string | null
  stderr?: string | null
  result_text?: string | null
  error?: string | null
  exit_code?: number | null
  duration_ms?: number | null
  created_at?: string | null
  finished_at?: string | null
  [key: string]: unknown
}

export interface MemberIntent {
  role?: string
  goal?: string
  scope?: string
  done_criteria?: string
  handoff_rule?: string
  text?: string
  /** 群组成员级深度思考：off=关闭，high=开启；未设置按 off。 */
  thinking?: 'off' | 'high'
  [key: string]: unknown
}

export interface IntentAsk {
  from?: string
  from_session_id?: string
  target?: string
  round_no?: number
  intent_ref?: string
  ask?: string
  expected_action?: string
  done_criteria?: string
  [key: string]: unknown
}

export interface IntentSignal {
  id: string
  group_id?: string
  scope?: 'group' | 'collab' | string
  session_id: string
  turn_id?: string | null
  kind: 'blocked' | 'need_info' | 'handoff' | string
  reason?: string
  details?: Record<string, unknown>
  status?: 'open' | 'resolved' | string
  created_at?: string
  resolved_at?: string | null
  resolved_by?: string | null
  [key: string]: unknown
}

export interface GroupMember {
  session_id: string
  role: string
  speak_order: number
  name?: string
  status?: string
  connection_state?: string
  model_display_name?: string
  model_config_id?: string | null
  /** 三值：true=支持，false=不支持/未标记，null=尚未绑定可用模型。 */
  model_supports_thinking?: boolean | null
  workspace_path?: string | null
  /** 26 + 结构化意图：legacy 字符串或 {role, goal, scope, done_criteria, handoff_rule} */
  member_intent?: string | MemberIntent
  agent_id?: string | null
  execution_mode?: 'agent' | 'chat_reviewer'
  reviewer_slot?: '' | 'reviewer_a' | 'reviewer_b'
  [key: string]: unknown
}

export interface ReviewFinding {
  severity?: string
  file?: string
  line?: number | string
  reason?: string
  required_fix?: string
  [key: string]: unknown
}

export interface ReviewReport {
  id: string
  round_id: string
  reviewer_slot: 'reviewer_a' | 'reviewer_b' | string
  reviewer_session_id?: string | null
  verdict: 'PASS' | 'REWORK' | 'INVALID' | string
  findings: ReviewFinding[]
  summary?: string
  error?: string
  status: string
  created_at?: string | null
  [key: string]: unknown
}

export interface ReviewRound {
  id: string
  group_id: string
  task_id?: string
  round_no: number
  worker_session_id?: string | null
  worker_turn_id?: string | null
  evidence_hash?: string
  evidence?: Record<string, unknown>
  decision: 'COMPLETE' | 'REWORK' | 'BLOCKED' | string
  decision_json?: Record<string, unknown>
  status: string
  error?: string
  reports: ReviewReport[]
  created_at?: string | null
  updated_at?: string | null
  [key: string]: unknown
}

export interface GroupRoute {
  id?: string
  source_session_id: string
  target_session_id: string
  direction: 'one_way' | 'two_way'
  header_text: string
  footer_text: string
}

export interface GroupProgress {
  group_id?: string
  status?: string
  collaboration_status?: string | null
  delivery_count?: number
  turn_count?: number
  max_rounds?: number
  round_no?: number
  verdict?: 'accepted' | 'rejected' | null
  verdict_reason?: string | null
  pending_interjections?: number
  auto_relay?: boolean
  current_speaker?: string | null
  next_speaker?: string | null
  ended_reason?: string | null
  budget?: Json | null
  [key: string]: unknown
}

export interface GroupMessage {
  id: string
  message_id?: string
  conversation_id?: string
  sequence?: number
  session_id?: string | null
  sender?: string
  role?: 'user' | 'agent' | string
  kind?: 'group' | 'round' | 'verdict' | 'retry' | 'intent' | string
  content: string
  turn_id?: string | null
  created_at?: string | null
  status?: string
  round_no?: number | null
  /** 结构化意图：intent_ask（本轮 ask）或 intent 信号元数据（signal_id/signal_kind/reason） */
  metadata?: Record<string, unknown>
  [key: string]: unknown
}

export interface GroupSession {
  id: string
  group_id: string
  title?: string
  objective?: string
  workspace_id?: string | null
  status?: string
  current_round?: number
  max_rounds?: number
  budget_policy_id?: string | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface Group {
  id: string
  name: string
  objective?: string
  status: string
  workspace_path?: string | null
  speak_policy?: string
  max_rounds?: number
  /** F-13：接力失败重试上限（0 = 不重试） */
  retry_limit?: number
  auto_relay?: boolean
  collaboration_id?: string | null
  task_id?: string | null
  ended_reason?: string | null
  members?: GroupMember[]
  routes?: GroupRoute[]
  progress?: GroupProgress
  /** 结构化意图：成员 open 的意图信号（blocked / need_info / handoff） */
  intent_signals?: IntentSignal[]
  /** D-1：本轮各成员完成判据自报（末位验收聚合依据） */
  done_criteria_reports?: Json[]
  review_rounds?: ReviewRound[]
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface Task {
  id: string
  title: string
  status: string
  goal?: string
  owner_session_id?: string | null
  progress?: Json
  budget?: Json
  constraints?: Json
  acceptance?: Json
  created_at?: string
  updated_at?: string
  started_at?: string | null
  ended_at?: string | null
  [key: string]: unknown
}

export interface PlanItem {
  id: string
  task_id?: string
  baseline_id?: string | null
  baseline_item_id?: string | null
  title: string
  criteria?: string
  status?: string
  source?: 'human' | 'agent' | string
  parent_item_id?: string | null
  parent_revision?: number
  revision?: number
  approval_status?: string
  reason?: string
  patch?: Record<string, unknown>
  superseded_by?: string | null
  locked?: boolean
  seq?: number
  created_at?: string
  updated_at?: string
}

export interface PlanBaseline {
  id: string
  task_id?: string
  version: number
  items: PlanItem[]
  created_by?: string
  created_at?: string
  locked?: boolean
  is_current?: boolean
  source?: 'human' | 'agent' | string
  approval_status?: 'approved' | 'pending_approval' | 'rejected' | string
  approved_by?: string
}

export interface PlanBaselineHistoryEntry {
  id: string
  version: number
  created_by?: string
  created_at?: string
  locked?: boolean
  is_current?: boolean
  item_count?: number
  source?: 'human' | 'agent' | string
  approval_status?: 'approved' | 'pending_approval' | 'rejected' | string
  approved_by?: string
}

export interface PlanEvent {
  id?: string
  event_id?: string
  task_id?: string
  seq?: number
  kind: string
  source?: string
  actor?: string
  correlation_id?: string | null
  caused_by?: string | null
  payload?: Json
  created_at?: string
}

export interface TaskPlan {
  task_id: string
  baseline: PlanBaseline | null
  baseline_history: PlanBaselineHistoryEntry[]
  items: PlanItem[]
  proposals: PlanItem[]
  superseded: PlanItem[]
  locked: boolean
  auto_approve_agent_plan?: boolean
  approval_policy?: 'human_only' | 'agent_reviewer' | 'auto' | string
  configured_approval_policy?: string
  approver_session_id?: string
  requires_human_approval?: string[]
  plan_events: PlanEvent[]
}

export interface StageArtifact {
  stage_id?: string
  revision?: number
  ref?: string
  commit_sha?: string | null
  intent_ref?: string | null
  changed_paths?: string[]
  summary?: string
  actor_session_id?: string
  created_at?: string
}

export interface StageReview {
  id?: string
  stage_id?: string
  revision?: number
  gate_role?: 'reviewer' | 'verifier' | string
  decision?: string
  feedback?: Json | string
  actor?: string
  event_id?: string
  created_at?: string
}

export interface StageVerificationCheck {
  name?: string
  cmd?: string
  exit_code?: number
  summary?: string
  evidence?: string
  changed_files?: string[]
}

export interface StageVerificationSuggestion {
  failed_criteria?: string
  reason?: string
  expected_change?: string
  scope_limit?: string
}

export interface StageVerificationReplay {
  commit?: string | null
  env?: Record<string, unknown>
  commands?: string[]
  baseline_commit?: string | null
  [key: string]: unknown
}

export interface CausalConsistencyCheck {
  name?: string
  ok?: boolean
  source?: 'llm' | 'rule' | string
  detail?: string
  evidence?: Record<string, unknown>
}

export interface CausalOverrideAttempt {
  check?: string
  claimed_ok?: boolean | null
  claimed_source?: string
  actual_ok?: boolean
  rejected?: boolean
  detail?: string
}

export interface CausalConsistency {
  stage_id?: string
  revision?: number
  passed?: boolean
  failed_checks?: string[]
  scope_checked?: boolean
  checks?: CausalConsistencyCheck[]
  override_attempts?: CausalOverrideAttempt[]
  changed_paths?: string[]
  scope_paths?: string[]
  artifact_intent_ref?: string
  allowed_intent_refs?: string[]
  checked_at?: string
}

export interface StageVerificationReport {
  id?: string
  stage_id?: string
  revision?: number
  gate_role?: 'reviewer' | 'verifier' | string
  decision?: string
  requested_decision?: string
  objective_passed?: boolean
  causal_passed?: boolean
  causal_consistency?: CausalConsistency
  summary?: string
  checks?: StageVerificationCheck[]
  suggestions?: StageVerificationSuggestion[]
  replay?: StageVerificationReplay
  actor_session_id?: string | null
  created_at?: string
  report?: Json
}

export interface StageItem {
  stage_id: string
  task_id?: string
  plan_item_id?: string | null
  seq?: number
  title?: string
  status: string
  attempt?: number
  reject_count?: number
  max_rework?: number
  max_reject?: number
  current_revision?: number
  producer_session_id?: string | null
  reviewer_session_id?: string | null
  verifier_session_id?: string | null
  exit_criteria?: string[]
  scope_paths?: string[]
  scope_limit?: string
  substantive_change_required?: boolean
  trigger_intent_ref?: string
  trigger_event_id?: string
  trigger_kind?: string
  depends_on?: string[]
  baseline_paths?: string[]
  baseline_commit?: string | null
  rollback_to_stage_id?: string | null
  artifacts?: StageArtifact[]
  reviews?: StageReview[]
  verification_reports?: StageVerificationReport[]
  updated_at?: string
}

export interface StageEvent {
  event_id?: string
  stream_id?: string
  seq?: number
  kind: string
  actor_session_id?: string | null
  actor_source?: string
  correlation_id?: string | null
  caused_by?: string | null
  revision?: number | null
  payload?: Json
  created_at?: string
}

export interface TaskRepoMapping {
  workspace_path?: string | null
  repo_root?: string | null
  repo_required?: boolean
  push_remote?: string | null
  push_branch?: string | null
  auto_push_on_pass?: boolean
}

export interface PushGateInfo {
  enabled?: boolean
  eligible?: boolean
  ok?: boolean
  all_passed?: boolean
  reasons?: string[]
  reason_codes?: string[]
  blocked?: boolean
  commit?: string | null
  remote?: string | null
  branch?: string | null
  repo_root?: string | null
  workspace_path?: string | null
  workspace_scope?: string
  latest_event?: StageEvent | null
  last_pushed?: StageEvent | null
  events?: StageEvent[]
  error?: string
}

export interface StageSync {
  task_id: string
  task_status?: string | null
  stream_id?: string
  stream_version?: number
  stages: StageItem[]
  events: StageEvent[]
  completed?: boolean
  has_stage_plan?: boolean
  repo_mapping?: TaskRepoMapping | null
  push_gate?: PushGateInfo | null
}

export interface Collaboration {
  id: string
  mode?: string
  direction?: string
  status?: string
  initiator_session_id?: string
  partner_session_id?: string
  member_session_ids?: string[]
  objective?: string
  max_deliveries?: number
  deliveries?: number
  intent_signals?: IntentSignal[]
  open_intent_signal?: IntentSignal | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface CollabEdge {
  source: string
  target: string
  mode?: string | null
}

export interface Subscription {
  id: string
  subscriber_session_id?: string
  collaboration_id?: string
  source_session_ids?: string[] | null
  event_kinds?: string[] | null
  trigger_mode?: string
  enabled?: boolean
  wake_authorized?: boolean
  priority?: number
  expires_at?: string | null
  [key: string]: unknown
}

export interface Supervisor {
  id: string
  name?: string
  display_name?: string
  target_session_id?: string | null
  target_session_ids?: string[] | null
  mode?: string
  enabled?: boolean
  model_config_id?: string | null
  rules?: Json[] | Json | null
  values?: Json
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface SupervisorAlert {
  id?: string
  supervisor_id?: string
  session_id?: string | null
  kind?: string
  level?: string
  severity?: string
  message?: string
  created_at?: string
  acknowledged?: boolean
  [key: string]: unknown
}

export interface MemorySpace {
  id: string
  kind: string
  name?: string
  owner_id?: string | null
  workgroup_id?: string | null
  status?: string
  archived_at?: string | null
  entry_count?: number
  created_at?: string
  [key: string]: unknown
}

export interface MemoryEntry {
  id: string
  space_id: string
  title?: string
  content: string
  kind?: string
  source?: string
  deleted?: boolean
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface MemoryGrant {
  id: string
  session_id: string
  space_id: string
  permission: string
  mode: string
  ttl_seconds?: number | null
  revoked?: boolean
  created_at?: string
  expires_at?: string | null
  [key: string]: unknown
}

export interface TurnError {
  turn_id?: string
  session_id?: string
  code?: string
  message?: string
  category?: string
  trace_id?: string
  created_at?: string
  [key: string]: unknown
}

export interface SessionContext {
  session: Session
  permissions: Record<string, boolean>
  grants: Json[]
  subscriptions: Subscription[]
  subscription_status: Json
  collaborations: Collaboration[]
  signals: Json[]
  open_question?: IntentSignal | null
  task?: Task | null
  pending: number
  latest_error?: TurnError | null
  memory: { authorized: boolean; enabled: boolean; context_preview: string }
  supervisor?: Supervisor | null
}

export interface RuntimeEvent {
  type: 'event' | 'ping' | 'hello'
  kind?: string
  session_id?: string | null
  data?: Json
  ts?: number
  occurred_at?: string
  event_id?: string
  seq?: number
  trace_id?: string | null
  backend_pid?: number
  clients?: number
}

export interface HealthInfo {
  status: string
  pid: number
  host: string
  port: number
  version: string
  started_at: number
  uptime_ms: number
  data_dir?: string | null
  log_dir?: string | null
  ready: boolean
  ws_clients: number
  db_version?: number | null
  [key: string]: unknown
}

export interface SemaphoreMetrics {
  limit: number
  in_use: number
  waiting: number
  acquired_total: number
  waited_total: number
  wait_ms?: { count?: number; avg?: number; max?: number }
}

export interface RuntimeMetrics {
  available: boolean
  generated_at?: string
  uptime_ms?: number
  queues?: {
    workers?: number
    busy_workers?: number
    queue_depth?: number
    max_worker_queue?: number
    pending_by_session?: Record<string, number>
  }
  inference_semaphore?: SemaphoreMetrics
  tool_semaphore?: SemaphoreMetrics
  tool_output?: { capped_total?: number; max_result_chars?: number }
  deliveries?: {
    backlog?: number
    queued?: number
    claimed?: number
    running?: number
    uncertain?: number
    failed?: number
    completed?: number
  }
  watchdog?: {
    interval_s?: number
    scans_total?: number
    compensated_sessions_total?: number
    last_woken_sessions?: number
    last_run_at?: string | null
  }
  context_budget?: { truncated_total?: number; last_audit?: Json | null }
  [key: string]: unknown
}

export interface DirEntry {
  name: string
  path: string
  kind: 'dir' | 'drive' | 'root'
  is_dir?: boolean
}

export interface FsListing {
  path: string
  parent?: string | null
  entries: DirEntry[]
  shortcuts?: DirEntry[]
}

export interface ProbeResult {
  ok?: boolean
  latency_ms?: number
  error?: string | null
  detail?: string
  [key: string]: unknown
}

export interface UsageSummary {
  requests?: number
  tool_calls?: number
  input_tokens?: number
  output_tokens?: number
  total_tokens?: number
  cache_read_tokens?: number
  [key: string]: unknown
}

export interface LiveTool {
  callId: string
  name: string
  args: Json
  status: string
  resultText?: string | null
  error?: string | null
  durationMs?: number | null
  stdout?: string | null
}

export interface LiveTurn {
  sessionId: string
  turnId?: string | null
  text: string
  tools: LiveTool[]
  running: boolean
  status: string
  startedAt: number
  lastEvent?: string
}

export type ConnectionState =
  | 'disconnected'
  | 'connecting'
  | 'reconnecting'
  | 'connected'

export type BackendStatus = 'starting' | 'online' | 'offline'

// ---- Execution Control Plane (H4) ----
export type BudgetStatus = 'healthy' | 'warning' | 'exhausted'
export type ProgressStatus = 'advancing' | 'stalled' | 'blocked' | 'regressing' | 'unknown'
export type PolicyDecision =
  | 'allow' | 'warn' | 'review' | 'approve' | 'partial_approve'
  | 'reject' | 'checkpoint_pause' | 'deny'
export type RecoveryStatus = 'pending' | 'restoring' | 'restored' | 'failed'
export type ControlStatus = 'paused_budget' | 'paused_review' | 'running' | null

export interface BudgetDimension {
  unit: string
  hard_cap: number
  consumed: number
  reserved: number
  available: number
}

export interface TaskBudgetSnapshot {
  task_id: string
  budget_status: BudgetStatus
  policy_version: number
  dimensions: Record<string, BudgetDimension>
  initial_grant: Record<string, number>
  extension_grant: Record<string, number>
  hard_cap: Record<string, number>
}

export interface ExecutionCheckpoint {
  checkpoint_id: string
  task_id: string
  created_at: string
  reason: string
  restorable: boolean
  checksum: string
  policy_version: number
  recovery_status: RecoveryStatus
}

export interface ExecutionControlStatus {
  task_id: string
  execution_status: string
  control_status: ControlStatus
  pause_reason: string | null
  latest_checkpoint_id: string | null
  supervisor_status: 'available' | 'unavailable'
  resumable: boolean
  checkpoint: ExecutionCheckpoint | null
  updated_at: string
}

export interface ProgressSnapshot {
  task_id: string
  status: ProgressStatus
  reason: string
  evidence: {
    tool_calls: number
    tool_success: number
    test_failures: number
    test_passes: number
    workspace_changed: boolean
  }
}

export interface BudgetRequest {
  id: string
  task_id: string
  requested_budget: Record<string, number>
  approved_budget: Record<string, number>
  decision: 'pending' | 'approve' | 'partial_approve' | 'reject' | 'deny'
  reason: string
  evidence_refs: string[]
  created_at: string
  decided_at: string | null
}

export interface BudgetDecisionEnvelope {
  progress: ProgressSnapshot
  grant: BudgetRequest | null
  decision: {
    decision: PolicyDecision
    reason: string
    evidence_refs: string[]
  }
  reason: string
}

export interface CompactionAudit {
  kind: 'compaction_audit'
  session_id: string
  turn_id: string
  executor: string
  fallback_used: boolean
  fallback_reason?: string
  tokens_before: number
  tokens_after: number
  saved_tokens: number
  duration_ms: number
  source_watermark: number
  source_message_count: number
  transcript_truncated: boolean
  pinned_hash: string
  switch_point: string
  stable_only: boolean
  incremental: boolean
  summary_chars: number
  warnings: string[]
  ok: boolean
  recorded_at: string
}

export interface CompactionMetrics {
  runs_total?: number
  tokens_before_total?: number
  tokens_after_total?: number
  fallback_total?: number
  external_attempts_total?: number
  external_failures_total?: number
  background_completed_total?: number
  background_failures_total?: number
  background_applied_total?: number
  turn_boundary_forced_total?: number
  force_blocked_total?: number
  force_cooldown_skipped_total?: number
  force_cooldown_blocked_total?: number
  force_cooldown_reset_total?: number
  auto_compaction_paused_total?: number
  switch_latency_ms?: { count: number; avg: number; p50: number; p95: number; p99: number; max: number }
  force_switch_ms?: { count: number; avg: number; p50: number; p95: number; p99: number; max: number }
  last_fraction_permille?: number
  last_audit?: CompactionAudit | null
  last_pressure?: Record<string, unknown> | null
  manager?: Record<string, unknown> | null
}

export interface ContextManagerSettings {
  enabled: boolean
  executor: 'builtin' | 'external'
  pre_fraction: number
  snapshot_fraction: number
  compact_fraction: number
  force_fraction: number
  keep_messages: number
  pinned_max_tokens: number
  external_base_url: string
  external_model: string
  external_api_key_env: string
  external_timeout_s: number
  cooldown_seconds: number
  block_cooldown_seconds: number
  auto_compaction_paused: boolean
  max_transcript_chars: number
  external_ack_full_history: boolean
  external_include_tool_results: boolean
  external_api_key_configured?: boolean
  metrics?: CompactionMetrics
}
