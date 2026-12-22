import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  Clock3,
  GitBranch,
  Lock,
  LockOpen,
  Pencil,
  Plus,
  RotateCcw,
  ShieldCheck,
  Trash2,
  Unlock,
  X,
} from 'lucide-react'
import { api } from '../../api/endpoints'
import { qk, useTaskPlan, useTaskStages } from '../../api/queries'
import type { PlanItem, StageItem } from '../../api/types'
import { useAppStore } from '../../stores/app'
import { useT } from '../../lib/i18n'
import { formatTime } from '../../lib/utils'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog'
import { Panel, SectionTitle } from '../../components/ui/page'
import {
  buildBaselinePayload,
  buildDecisionPayload,
  eventDotTone,
  eventSummary,
  eventTone,
  reviewReason,
  stageStatusTone,
  verificationDecisionTone,
} from './task-planning-utils'

interface Props {
  taskId: string
  sessionIds: string[]
  ownerSessionId?: string | null
  sessionNameById: Map<string, string>
}

type DraftItem = { id?: string; title: string; criteria: string }
type DecisionKind = 'pass' | 'rework' | 'reject'

const inputClass =
  'w-full rounded-md border border-border bg-surface-2 px-2.5 py-1.5 text-[12px] text-fg outline-none placeholder:text-fg-subtle focus:border-[var(--border-focus)]'

export function TaskPlanningPanel({ taskId, sessionIds, ownerSessionId, sessionNameById }: Props) {
  const t = useT()
  const queryClient = useQueryClient()
  const plan = useTaskPlan(taskId)
  const stagesQuery = useTaskStages(taskId)
  const pushToast = useAppStore((state) => state.pushToast)

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState<DraftItem[]>([])
  const [rejecting, setRejecting] = useState<string | null>(null)
  const [rejectReason, setRejectReason] = useState('')
  const [rejectingBaseline, setRejectingBaseline] = useState(false)
  const [baselineRejectReason, setBaselineRejectReason] = useState('')
  const [noDiffItemIds, setNoDiffItemIds] = useState<string[]>([])
  const [producerRole, setProducerRole] = useState('')
  const [reviewerRole, setReviewerRole] = useState('')
  const [verifierRole, setVerifierRole] = useState('')

  const [artifactStage, setArtifactStage] = useState<string | null>(null)
  const [artifactRef, setArtifactRef] = useState('')
  const [artifactCommit, setArtifactCommit] = useState('')
  const [artifactIntentRef, setArtifactIntentRef] = useState('')
  const [artifactChangedPaths, setArtifactChangedPaths] = useState('')
  const [artifactSummary, setArtifactSummary] = useState('')

  const [repoRoot, setRepoRoot] = useState('')
  const [repoRequired, setRepoRequired] = useState(false)
  const [pushRemote, setPushRemote] = useState('origin')
  const [pushBranch, setPushBranch] = useState('')
  const [repoAutoPush, setRepoAutoPush] = useState(false)
  const [revertingCommit, setRevertingCommit] = useState<string | null>(null)
  const [revertReason, setRevertReason] = useState('')

  const [decisionStage, setDecisionStage] = useState<StageItem | null>(null)
  const [decision, setDecision] = useState<DecisionKind>('pass')
  const [feedback, setFeedback] = useState('')
  const [rollbackTo, setRollbackTo] = useState('')
  const [replan, setReplan] = useState(false)

  useEffect(() => {
    setError(null)
    setEditing(false)
    setRevertingCommit(null)
    setRevertReason('')
    setNoDiffItemIds([])
    setRejectingBaseline(false)
    setBaselineRejectReason('')
  }, [taskId])

  const stageData = stagesQuery.data
  useEffect(() => {
    const mapping = stageData?.repo_mapping
    if (!mapping) return
    setRepoRoot(mapping.repo_root ?? '')
    setRepoRequired(Boolean(mapping.repo_required))
    setPushRemote(mapping.push_remote || 'origin')
    setPushBranch(mapping.push_branch ?? '')
    setRepoAutoPush(Boolean(mapping.auto_push_on_pass))
  }, [taskId, stageData?.repo_mapping?.repo_root, stageData?.repo_mapping?.repo_required, stageData?.repo_mapping?.push_remote, stageData?.repo_mapping?.push_branch, stageData?.repo_mapping?.auto_push_on_pass])

  useEffect(() => {
    let cancelled = false
    Promise.resolve(api.taskRepo(taskId))
      .then((mapping) => {
        if (cancelled || !mapping) return
        if (mapping.repo_root !== undefined) setRepoRoot(mapping.repo_root ?? '')
        if (mapping.repo_required !== undefined) setRepoRequired(Boolean(mapping.repo_required))
        if (mapping.push_remote) setPushRemote(mapping.push_remote)
        if (mapping.push_branch !== undefined) setPushBranch(mapping.push_branch ?? '')
        if (mapping.auto_push_on_pass !== undefined) setRepoAutoPush(Boolean(mapping.auto_push_on_pass))
      })
      .catch(() => {})
    return () => { cancelled = true }
  }, [taskId])

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: qk.taskPlan(taskId) }),
      queryClient.invalidateQueries({ queryKey: qk.taskStages(taskId) }),
      queryClient.invalidateQueries({ queryKey: qk.task(taskId) }),
      queryClient.invalidateQueries({ queryKey: ['tasks'] }),
    ])
  }

  async function run(action: () => Promise<unknown>, okMessage?: string) {
    setBusy(true)
    setError(null)
    try {
      await action()
      await refresh()
      if (okMessage) pushToast({ kind: 'success', title: okMessage })
      return true
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err)
      setError(t('planning.errorPrefix', { error: message }))
      pushToast({ kind: 'error', title: t('planning.errorPrefix', { error: message }) })
      return false
    } finally {
      setBusy(false)
    }
  }

  const planData = plan.data
  const baseline = planData?.baseline ?? null
  const baselineStatus = baseline?.approval_status ?? 'approved'
  const baselinePending = baselineStatus === 'pending_approval'
  const baselineRejected = baselineStatus === 'rejected'
  const baselineUsable = Boolean(baseline && !baselinePending && !baselineRejected)
  const configuredApprovalPolicy = String(
    planData?.configured_approval_policy ?? planData?.approval_policy ?? 'human_only',
  )
  const effectiveApprovalPolicy = String(planData?.approval_policy ?? configuredApprovalPolicy)
  const approverSessionId = String(planData?.approver_session_id ?? '')
  const requiresHumanApproval = planData?.requires_human_approval ?? []
  const requiresHumanBaseline = requiresHumanApproval.includes('baseline')
  const autoApproveAgentPlan = Boolean(planData?.auto_approve_agent_plan)
  const defaultApprover = sessionIds.find((sid) => sid !== ownerSessionId) || sessionIds[0] || ''
  const latestBaselineEvent = [...(planData?.plan_events ?? [])].reverse().find((event) => {
    const payload = (event.payload ?? {}) as Record<string, unknown>
    return String(payload.baseline_id ?? '') === String(baseline?.id ?? '')
  })
  const baselineEscalated = baselinePending && latestBaselineEvent?.kind === 'plan.baseline_escalated'
  const approvalLabel = (status?: string) => (
    status ? t(`planning.approvalStatus.${status}`) : t('planning.approvalStatus.approved')
  )
  const baselineSourceLabel = (source?: string) => (
    source === 'agent' ? t('planning.baselineSourceAgent') : t('planning.baselineSourceHuman')
  )
  const locked = Boolean(planData?.locked)
  const items = planData?.items ?? []
  const proposals = planData?.proposals ?? []
  const superseded = planData?.superseded ?? []
  const history = planData?.baseline_history ?? []
  const stageList = useMemo(
    () => [...(stageData?.stages ?? [])].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0)),
    [stageData?.stages],
  )
  const events = stageData?.events ?? []
  const awaiting = stageList.find(
    (stage) => stage.status === 'awaiting_review' || stage.status === 'awaiting_verification',
  )
  const reworking = stageList.find((stage) => stage.status === 'reworking')
  const escalated = stageList.find((stage) => stage.status === 'escalated' || stage.status === 'rejected')

  const gate = stageData?.push_gate
  const mapping = stageData?.repo_mapping
  const latestPushEvent = gate?.latest_event ?? null
  const latestPushedEvent = gate?.last_pushed ?? null
  const pushPayload = (latestPushEvent?.payload ?? {}) as Record<string, unknown>
  const pushedPayload = (latestPushedEvent?.payload ?? {}) as Record<string, unknown>
  const pushReasons = gate?.reasons ?? []
  const pushedCurrentCommit = Boolean(
    gate?.commit && latestPushedEvent
    && String(pushedPayload.commit ?? '') === String(gate.commit),
  )

  async function saveRepoMapping() {
    await run(
      () => api.setTaskRepo(taskId, {
        repo_root: repoRoot.trim() || null,
        repo_required: repoRequired,
        push_remote: pushRemote.trim() || 'origin',
        push_branch: pushBranch.trim() || null,
        auto_push_on_pass: repoAutoPush,
      }),
      t('planning.repoSaved'),
    )
  }

  async function revertPush() {
    if (!revertingCommit) return
    const ok = await run(
      () => api.revertTaskPush(taskId, { commit: revertingCommit, reason: revertReason.trim() }),
      t('planning.pushReverted'),
    )
    if (ok) {
      setRevertingCommit(null)
      setRevertReason('')
    }
  }

  const producerDefault = ownerSessionId || sessionIds[0] || ''
  const reviewerDefault = sessionIds.find((sid) => sid !== producerDefault) || ''
  const verifierDefault = sessionIds.find(
    (sid) => sid !== producerDefault && sid !== reviewerDefault,
  ) || ''
  useEffect(() => {
    setProducerRole(producerDefault)
    setReviewerRole(reviewerDefault)
    setVerifierRole(verifierDefault)
  }, [taskId, producerDefault, reviewerDefault, verifierDefault])
  const canPlanStages = Boolean(
    producerRole && reviewerRole && verifierRole
    && new Set([producerRole, reviewerRole, verifierRole]).size === 3
    && sessionIds.includes(producerRole)
    && sessionIds.includes(reviewerRole)
    && sessionIds.includes(verifierRole),
  )
  const sessionLabel = (sid?: string | null) => (sid ? sessionNameById.get(sid) ?? sid : '—')

  function beginEdit() {
    const source = (baseline?.items ?? items).map((item) => ({
      id: item.id,
      title: item.title,
      criteria: item.criteria ?? '',
    }))
    setDraft(source.length ? source : [{ title: '', criteria: '' }])
    setEditing(true)
  }

  async function saveBaseline() {
    const payload = buildBaselinePayload(draft)
    if (payload.items.length === 0) {
      setError(t('planning.emptyTitle'))
      return
    }
    const ok = await run(
      () => api.setTaskPlanBaseline(taskId, payload),
      t('planning.saved'),
    )
    if (ok) setEditing(false)
  }

  async function submitArtifact() {
    if (!artifactStage) return
    const ok = await run(
      () => api.submitTaskStageArtifact(taskId, artifactStage, {
        ref: artifactRef.trim(),
        commit_sha: artifactCommit.trim() || undefined,
        intent_ref: artifactIntentRef.trim() || undefined,
        changed_paths: artifactChangedPaths
          .split(/[\n,]+/)
          .map((item) => item.trim())
          .filter(Boolean),
        summary: artifactSummary.trim(),
        request_review: true,
      }),
      t('planning.reviewRequested'),
    )
    if (ok) {
      setArtifactStage(null)
      setArtifactRef('')
      setArtifactCommit('')
      setArtifactIntentRef('')
      setArtifactChangedPaths('')
      setArtifactSummary('')
    }
  }

  function openDecision(stage: StageItem, kind: DecisionKind) {
    setDecisionStage(stage)
    setDecision(kind)
    setFeedback('')
    setReplan(false)
    const previous = stageList.find((candidate) => (candidate.seq ?? 0) < (stage.seq ?? 0))
    setRollbackTo(previous?.stage_id ?? '')
  }

  async function submitDecision() {
    if (!decisionStage) return
    const payload = buildDecisionPayload(decisionStage, decision, feedback, rollbackTo, replan)
    const ok = await run(
      () => api.decideTaskStage(taskId, decisionStage.stage_id, payload),
      t('planning.stageSaved'),
    )
    if (ok) setDecisionStage(null)
  }

  if (plan.isLoading && !plan.data) {
    return null
  }

  return (
    <div className="flex flex-col gap-4">
      <Panel className="flex flex-col gap-4 px-4 py-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <SectionTitle>{t('planning.title')}</SectionTitle>
            <p className="mt-1 text-[11px] leading-relaxed text-fg-subtle">{t('planning.hint')}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {baseline ? (
              <Badge variant={locked ? 'warning' : 'success'}>
                {locked ? <Lock size={11} className="mr-1 inline" /> : <LockOpen size={11} className="mr-1 inline" />}
                {t('planning.version', { version: baseline.version })}
              </Badge>
            ) : null}
            <Button
              size="sm"
              variant="secondary"
              disabled={busy || !baseline || !baselineUsable}
              onClick={() => run(() => api.lockTaskPlan(taskId, { locked: !locked }), t('planning.saved'))}
            >
              {locked ? <LockOpen size={13} /> : <Lock size={13} />}
              {locked ? t('planning.unlock') : t('planning.lock')}
            </Button>
            <Button size="sm" variant="default" disabled={busy || locked} onClick={beginEdit}>
              <Pencil size={13} /> {t('planning.edit')}
            </Button>
            <label className="flex items-center gap-1.5 text-[10px] text-fg-muted" title={t('planning.approvalPolicyHint')}>
              <span>{t('planning.approvalPolicy')}</span>
              <select
                data-testid="approval-policy-select"
                className="rounded-md border border-border bg-surface-2 px-1.5 py-1 text-[10px] text-fg"
                value={effectiveApprovalPolicy}
                disabled={busy}
                onChange={(event) => void run(
                  () => api.setTaskPlanSettings(taskId, {
                    approval_policy: event.target.value,
                    approver_session_id: event.target.value === 'agent_reviewer'
                      ? (approverSessionId || defaultApprover)
                      : '',
                  }),
                  t('planning.saved'),
                )}
              >
                <option value="human_only">{t('planning.approvalPolicy.human_only')}</option>
                <option value="agent_reviewer">{t('planning.approvalPolicy.agent_reviewer')}</option>
                <option value="auto">{t('planning.approvalPolicy.auto')}</option>
              </select>
            </label>
            {effectiveApprovalPolicy === 'agent_reviewer' ? (
              <label className="flex items-center gap-1.5 text-[10px] text-fg-muted">
                <span>{t('planning.approverSession')}</span>
                <select
                  data-testid="approver-session-select"
                  className="rounded-md border border-border bg-surface-2 px-1.5 py-1 text-[10px] text-fg"
                  value={approverSessionId}
                  disabled={busy}
                  onChange={(event) => void run(
                    () => api.setTaskPlanSettings(taskId, {
                      approval_policy: 'agent_reviewer',
                      approver_session_id: event.target.value,
                    }),
                    t('planning.saved'),
                  )}
                >
                  <option value="">{t('planning.approverSessionPlaceholder')}</option>
                  {sessionIds.map((sid) => (
                    <option key={sid} value={sid}>{sessionLabel(sid)}</option>
                  ))}
                </select>
              </label>
            ) : null}
            <label className="flex items-center gap-1.5 text-[10px] text-fg-muted" title={t('planning.requiresHumanBaselineHint')}>
              <input
                type="checkbox"
                data-testid="requires-human-baseline"
                checked={requiresHumanBaseline}
                disabled={busy}
                onChange={(event) => void run(
                  () => api.setTaskPlanSettings(taskId, {
                    requires_human_approval: event.target.checked ? ['baseline'] : [],
                  }),
                  t('planning.saved'),
                )}
              />
              {t('planning.requiresHumanBaseline')}
            </label>
          </div>
        </div>

        <p className="text-[10px] leading-relaxed text-fg-subtle">{t('planning.approvalPolicyHint')}</p>
        {autoApproveAgentPlan ? (
          <p className="text-[10px] leading-relaxed text-fg-subtle">{t('planning.autoApproveAgentPlanHint')}</p>
        ) : null}
        {requiresHumanBaseline ? (
          <p className="text-[10px] leading-relaxed text-fg-subtle">{t('planning.requiresHumanBaselineHint')}</p>
        ) : null}

        {error ? (
          <p className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger">{error}</p>
        ) : null}
        {locked ? (
          <p className="rounded-md border border-warning/40 bg-warning-dim px-2.5 py-1.5 text-[11px] text-warning">
            {t('planning.lockedHint')}
          </p>
        ) : null}

        {editing ? (
          <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2 p-3">
            <div className="text-[12px] font-medium text-fg">{t('planning.edit')}</div>
            {draft.map((row, index) => (
              <div key={row.id ?? `new-${index}`} className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                <input
                  className={inputClass}
                  value={row.title}
                  placeholder={t('planning.titlePh')}
                  onChange={(event) => {
                    const next = [...draft]
                    next[index] = { ...row, title: event.target.value }
                    setDraft(next)
                  }}
                />
                <input
                  className={inputClass}
                  value={row.criteria}
                  placeholder={t('planning.criteriaPh')}
                  onChange={(event) => {
                    const next = [...draft]
                    next[index] = { ...row, criteria: event.target.value }
                    setDraft(next)
                  }}
                />
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label={t('planning.cancel')}
                  onClick={() => setDraft(draft.filter((_, idx) => idx !== index))}
                >
                  <Trash2 size={13} />
                </Button>
              </div>
            ))}
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="ghost" onClick={() => setDraft([...draft, { title: '', criteria: '' }])}>
                <Plus size={13} /> {t('planning.addItem')}
              </Button>
              <Button size="sm" variant="default" disabled={busy} onClick={() => void saveBaseline()}>
                {t('planning.save')}
              </Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => setEditing(false)}>
                {t('planning.cancel')}
              </Button>
            </div>
          </div>
        ) : null}

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_290px]">
          {/* 主区：人类基线与 Agent 迭代合并视图 */}
          <div className="flex min-w-0 flex-col gap-3">
            {baseline && baselinePending ? (
              <div
                data-testid="baseline-pending-panel"
                className="rounded-lg border border-warning/40 bg-warning-dim px-3 py-3"
              >
                <p className="text-[12px] font-medium text-warning" data-testid="baseline-pending-title">
                  {baselineEscalated
                    ? t('planning.agentBaselineEscalated', { version: baseline.version })
                    : effectiveApprovalPolicy === 'agent_reviewer' && approverSessionId
                      ? t('planning.agentBaselinePendingAgent', {
                        version: baseline.version,
                        approver: sessionLabel(approverSessionId),
                      })
                      : t('planning.agentBaselinePending', { version: baseline.version })}
                </p>
                <ul className="mt-2 flex flex-col gap-1.5">
                  {(baseline.items ?? []).map((item) => (
                    <li key={item.id} className="rounded-md border border-border bg-surface-1 px-2.5 py-1.5">
                      <div className="text-[12px] font-medium text-fg">{item.title}</div>
                      {item.criteria ? <p className="mt-0.5 text-[11px] text-fg-muted">{item.criteria}</p> : null}
                    </li>
                  ))}
                </ul>
                {rejectingBaseline ? (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <input
                      className={inputClass}
                      data-testid="baseline-reject-reason"
                      value={baselineRejectReason}
                      placeholder={t('planning.reason')}
                      onChange={(event) => setBaselineRejectReason(event.target.value)}
                    />
                    <Button
                      size="sm"
                      variant="danger"
                      disabled={busy}
                      onClick={() => {
                        void run(
                          () => api.decideTaskPlanBaseline(taskId, {
                            decision: 'reject', reason: baselineRejectReason.trim(),
                          }),
                          t('planning.baselineRejected'),
                        ).then((ok) => {
                          if (ok) {
                            setRejectingBaseline(false)
                            setBaselineRejectReason('')
                          }
                        })
                      }}
                    >
                      {t('planning.rejectBaseline')}
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setRejectingBaseline(false)}>
                      <X size={12} />
                    </Button>
                  </div>
                ) : (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant="default"
                      disabled={busy}
                      onClick={() => void run(
                        () => api.decideTaskPlanBaseline(taskId, { decision: 'accept' }),
                        t('planning.baselineApproved'),
                      )}
                    >
                      {t('planning.approveBaseline')}
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => {
                        setBaselineRejectReason('')
                        setRejectingBaseline(true)
                      }}
                    >
                      {t('planning.rejectBaseline')}
                    </Button>
                  </div>
                )}
              </div>
            ) : null}
            {baseline && baselineRejected ? (
              <p
                data-testid="baseline-rejected-panel"
                className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger"
              >
                {t('planning.agentBaselineRejected', { version: baseline.version })}
              </p>
            ) : null}
            <div className="text-[11px] font-medium uppercase tracking-wide text-fg-subtle">
              {t('planning.merged')}
            </div>
            {!baseline && items.length === 0 ? (
              <p className="rounded-lg border border-dashed border-border px-3 py-4 text-[12px] text-fg-subtle">
                {t('planning.empty')}
              </p>
            ) : (
              <ul className="flex flex-col gap-2">
                {items.map((item) => (
                  <PlanItemRow key={item.id} item={item} t={t} locked={locked} busy={busy} onLock={(next) => void run(() => api.lockTaskPlan(taskId, { locked: next, item_id: item.id }), t('planning.saved'))} />
                ))}
              </ul>
            )}

            <div className="mt-2 border-t border-border pt-3">
              <div className="text-[11px] font-medium text-fg-muted">
                {t('planning.proposals', { count: proposals.length })}
              </div>
              {proposals.length === 0 ? (
                <p className="mt-1 text-[11px] text-fg-subtle">{t('planning.noProposals')}</p>
              ) : (
                <ul className="mt-2 flex flex-col gap-2">
                  {proposals.map((item) => (
                    <li key={item.id} className="rounded-lg border border-accent/40 bg-accent-dim/40 px-3 py-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="accent" className="text-[10px]">{t('planning.source.agent')}</Badge>
                        <span className="text-[12px] font-medium text-fg">{item.title}</span>
                        <span className="text-[10px] text-fg-subtle">
                          {String((item.patch as Record<string, unknown> | undefined)?.action ?? 'add')} · {t('planning.revision', { revision: item.revision ?? 1 })}
                        </span>
                      </div>
                      {item.criteria ? <p className="mt-1 text-[11px] text-fg-muted">{item.criteria}</p> : null}
                      {item.reason ? <p className="mt-1 text-[11px] text-fg-subtle">{t('planning.reason')}: {item.reason}</p> : null}
                      {rejecting === item.id ? (
                        <div className="mt-2 flex flex-wrap items-center gap-2">
                          <input
                            className={inputClass}
                            value={rejectReason}
                            placeholder={t('planning.reason')}
                            onChange={(event) => setRejectReason(event.target.value)}
                          />
                          <Button
                            size="sm"
                            variant="danger"
                            disabled={busy}
                            onClick={() => {
                              void run(
                                () => api.decideTaskPlanProposal(taskId, item.id, { decision: 'reject', reason: rejectReason.trim() }),
                                t('planning.saved'),
                              ).then((ok) => {
                                if (ok) setRejecting(null)
                              })
                            }}
                          >
                            {t('planning.reject')}
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setRejecting(null)}>
                            <X size={12} />
                          </Button>
                        </div>
                      ) : (
                        <div className="mt-2 flex flex-wrap items-center gap-2">
                          <Button
                            size="sm"
                            variant="default"
                            disabled={busy}
                            onClick={() => void run(() => api.decideTaskPlanProposal(taskId, item.id, { decision: 'accept' }), t('planning.saved'))}
                          >
                            {t('planning.approve')}
                          </Button>
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={busy}
                            onClick={() => {
                              setRejectReason('')
                              setRejecting(item.id)
                            }}
                          >
                            {t('planning.reject')}
                          </Button>
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {superseded.length > 0 ? (
              <div className="mt-2 border-t border-border pt-3">
                <div className="text-[11px] font-medium text-fg-subtle">
                  {t('planning.superseded', { count: superseded.length })}
                </div>
                <ul className="mt-1.5 flex flex-col gap-1">
                  {superseded.map((item) => (
                    <li key={item.id} className="flex flex-wrap items-center gap-2 text-[11px] text-fg-subtle">
                      <span className="line-through">{item.title}</span>
                      <Badge variant="neutral" className="text-[9px]">
                        {item.source === 'agent' ? t('planning.source.agent') : t('planning.source.human')} · {t('planning.revision', { revision: item.revision ?? 1 })}
                      </Badge>
                      {item.reason ? <span className="truncate">— {item.reason}</span> : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>

          {/* 右侧：只读基线 + 历史 + 锁定 */}
          <aside className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-surface-2/60 p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 text-[12px] font-medium text-fg">
                <ShieldCheck size={14} /> {t('planning.baseline')}
              </span>
              {baseline ? (
                <Badge variant={locked ? 'warning' : 'success'} className="text-[10px]">
                  {t('planning.version', { version: baseline.version })}
                </Badge>
              ) : null}
            </div>
            {!baseline ? (
              <p className="text-[11px] text-fg-subtle">{t('planning.empty')}</p>
            ) : (
              <>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant="neutral" className="text-[9px]">
                    {baselineSourceLabel(baseline.source)}
                  </Badge>
                  <Badge
                    variant={baselinePending ? 'warning' : baselineRejected ? 'danger' : 'success'}
                    className="text-[9px]"
                  >
                    {approvalLabel(baselineStatus)}
                  </Badge>
                  <span className="text-[10px] text-fg-subtle">
                    {baseline.created_by ?? 'human'} · {baseline.created_at ? formatTime(baseline.created_at) : ''}
                  </span>
                </div>
                <ul className="flex flex-col gap-2">
                  {(baseline.items ?? []).map((item) => (
                    <li key={item.id} className="rounded-md border border-border bg-surface-1 px-2.5 py-2">
                      <div className="flex items-start justify-between gap-2">
                        <span className="text-[12px] font-medium text-fg">{item.title}</span>
                        <button
                          type="button"
                          disabled={busy || !baselineUsable}
                          aria-label={item.locked ? t('planning.unlock') : t('planning.lock')}
                          className="shrink-0 text-fg-subtle hover:text-fg disabled:opacity-40"
                          onClick={() => void run(() => api.lockTaskPlan(taskId, { locked: !item.locked, item_id: item.id }), t('planning.saved'))}
                        >
                          {item.locked ? <Lock size={12} /> : <Unlock size={12} />}
                        </button>
                      </div>
                      {item.criteria ? <p className="mt-1 text-[11px] leading-relaxed text-fg-muted">{item.criteria}</p> : null}
                      {!stageData?.has_stage_plan && baselineUsable ? (
                        <label className="mt-1.5 flex items-center gap-1.5 text-[10px] text-fg-subtle">
                          <input
                            type="checkbox"
                            data-testid={`no-diff-item-${item.id}`}
                            checked={noDiffItemIds.includes(item.id)}
                            onChange={(event) => setNoDiffItemIds((prev) => (
                              event.target.checked
                                ? [...new Set([...prev, item.id])]
                                : prev.filter((id) => id !== item.id)
                            ))}
                          />
                          {t('planning.noDiffStage')}
                        </label>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </>
            )}

            {history.length > 0 ? (
              <div className="border-t border-border pt-2">
                <div className="text-[11px] font-medium text-fg-muted">{t('planning.history')}</div>
                <ul className="mt-1.5 flex flex-col gap-1">
                  {history.map((entry) => (
                    <li key={entry.id} className="flex items-center justify-between gap-2 text-[10px] text-fg-subtle">
                      <span>{t('planning.version', { version: entry.version })}{entry.is_current ? ' · current' : ''}</span>
                      <span>
                        {entry.item_count ?? 0} 项 · {baselineSourceLabel(entry.source)} · {approvalLabel(entry.approval_status)}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </aside>
        </div>
      </Panel>

      <Panel className="flex flex-col gap-3 px-4 py-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <SectionTitle hint={t('planning.stageHint')}>
              <GitBranch size={14} className="mr-1 inline" /> {t('planning.stageTitle')}
            </SectionTitle>
            <p className="mt-1 text-[11px] text-fg-subtle">
              {t('planning.stageHint')}
              {stageData?.stream_version ? ` · ${t('planning.streamVersion', { version: stageData.stream_version })}` : ''}
            </p>
          </div>
          {!stageData?.has_stage_plan ? (
            <Button
              size="sm"
              variant="default"
              disabled={busy || items.length === 0 || !canPlanStages || !baselineUsable}
              title={canPlanStages ? undefined : t('planning.independentReviewerRequired')}
              onClick={() => void run(
                () => api.setTaskStages(taskId, {
                  from_baseline: true,
                  producer_session_id: producerRole || null,
                  reviewer_session_id: reviewerRole || null,
                  verifier_session_id: verifierRole || null,
                  no_diff_plan_item_ids: noDiffItemIds,
                }),
                t('planning.stageSaved'),
              )}
            >
              <GitBranch size={13} /> {t('planning.planStages')}
            </Button>
          ) : null}
        </div>
        {!stageData?.has_stage_plan ? (
          <div className="flex flex-wrap items-center gap-2 text-[10px] text-fg-subtle" data-testid="stage-role-selectors">
            <label className="flex items-center gap-1">
              <span>{t('planning.producer')}</span>
              <select
                aria-label={t('planning.producer')}
                data-testid="stage-producer-role"
                value={producerRole}
                disabled={busy}
                onChange={(event) => setProducerRole(event.target.value)}
                className="rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] text-fg"
              >
                {sessionIds.map((sid) => <option key={sid} value={sid}>{sessionLabel(sid)}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1">
              <span>{t('planning.reviewerA')}</span>
              <select
                aria-label={t('planning.reviewerA')}
                data-testid="stage-reviewer-role"
                value={reviewerRole}
                disabled={busy}
                onChange={(event) => setReviewerRole(event.target.value)}
                className="rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] text-fg"
              >
                {sessionIds.map((sid) => <option key={sid} value={sid}>{sessionLabel(sid)}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1">
              <span>{t('planning.verifierB')}</span>
              <select
                aria-label={t('planning.verifierB')}
                data-testid="stage-verifier-role"
                value={verifierRole}
                disabled={busy}
                onChange={(event) => setVerifierRole(event.target.value)}
                className="rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] text-fg"
              >
                {sessionIds.map((sid) => <option key={sid} value={sid}>{sessionLabel(sid)}</option>)}
              </select>
            </label>
          </div>
        ) : null}
        {!stageData?.has_stage_plan && !canPlanStages ? (
          <p
            data-testid="stage-role-required-hint"
            className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger"
          >
            {t('planning.independentReviewerRequired')}
          </p>
        ) : null}

        {awaiting ? (
          <p className="rounded-md border border-warning/40 bg-warning-dim px-2.5 py-1.5 text-[11px] text-warning">
            {t('planning.awaiting', { stage: awaiting.title ?? awaiting.stage_id, revision: awaiting.current_revision ?? 1 })}
          </p>
        ) : null}
        {reworking ? (
          <p className="rounded-md border border-warning/40 bg-warning-dim px-2.5 py-1.5 text-[11px] text-warning">
            {t('planning.reworkNotice', { stage: reworking.title ?? reworking.stage_id, attempt: reworking.attempt ?? 0 })}
          </p>
        ) : null}
        {escalated ? (
          <p className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger">
            {t('planning.escalated', { stage: escalated.title ?? escalated.stage_id })}
          </p>
        ) : null}

        <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2 px-3 py-3" data-testid="push-gate-panel">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[12px] font-medium text-fg">
              <ShieldCheck size={14} /> {t('planning.pushGate')}
              <Badge
                data-testid="push-gate-status"
                variant={!gate?.enabled ? 'neutral' : gate?.ok
                  ? (pushedCurrentCommit ? 'success' : 'accent')
                  : gate?.all_passed ? 'danger' : 'warning'}
              >
                {!gate?.enabled
                  ? t('planning.pushDisabled')
                  : gate?.ok
                    ? (pushedCurrentCommit ? t('planning.pushPushed') : t('planning.pushReadyNotPushed'))
                    : t('planning.pushBlocked')}
              </Badge>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={busy || !repoRequired}
                onClick={() => void run(() => api.pushTaskGate(taskId), t('planning.pushChecked'))}
              >
                {t('planning.pushAttempt')}
              </Button>
              <Button size="sm" variant="default" disabled={busy} onClick={() => void saveRepoMapping()}>
                {t('planning.repoSave')}
              </Button>
            </div>
          </div>
          <div className="grid gap-2 md:grid-cols-2 lg:grid-cols-4">
            <label className="flex flex-col gap-1 text-[10px] text-fg-muted">
              {t('planning.repoRoot')}
              <input
                className={inputClass}
                value={repoRoot}
                placeholder={mapping?.workspace_path ?? '/path/to/repo'}
                onChange={(event) => setRepoRoot(event.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-[10px] text-fg-muted">
              {t('planning.pushRemote')}
              <input
                className={inputClass}
                value={pushRemote}
                placeholder="origin"
                onChange={(event) => setPushRemote(event.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-[10px] text-fg-muted">
              {t('planning.pushBranch')}
              <input
                className={inputClass}
                value={pushBranch}
                placeholder={gate?.branch ?? 'main'}
                onChange={(event) => setPushBranch(event.target.value)}
              />
            </label>
            <label className="flex items-center gap-2 self-end pb-1.5 text-[11px] text-fg-muted">
              <input
                type="checkbox"
                data-testid="auto-push-on-pass"
                checked={repoAutoPush}
                onChange={(event) => setRepoAutoPush(event.target.checked)}
              />
              {t('planning.autoPushOnPass')}
            </label>
            <label className="flex items-center gap-2 self-end pb-1.5 text-[11px] text-fg-muted">
              <input
                type="checkbox"
                checked={repoRequired}
                onChange={(event) => setRepoRequired(event.target.checked)}
              />
              {t('planning.repoRequired')}
            </label>
          </div>
          <p className="text-[10px] leading-relaxed text-fg-subtle">
            {t('planning.pushGateHint')}
            {gate?.repo_root ? ` · repo: ${gate.repo_root}` : ''}
            {gate?.workspace_scope && gate.workspace_scope !== '.' ? ` · scope: ${gate.workspace_scope}` : ''}
            {gate?.commit ? ` · commit: ${gate.commit.slice(0, 12)}` : ''}
          </p>
          {(gate?.reason_codes ?? []).length > 0 ? (
            <div data-testid="push-gate-reason-codes" className="flex flex-wrap items-center gap-1">
              {(gate?.reason_codes ?? []).map((code) => (
                <Badge key={code} variant="danger" className="font-mono text-[9px]">{code}</Badge>
              ))}
            </div>
          ) : null}
          {pushReasons.length > 0 && gate?.enabled ? (
            <ul className="list-disc pl-4 text-[10px] leading-relaxed text-warning">
              {pushReasons.map((reason, idx) => <li key={idx}>{reason}</li>)}
            </ul>
          ) : null}
          {latestPushEvent ? (
            <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-1 px-2.5 py-1.5 text-[10px] text-fg-muted">
              <Badge variant={eventTone(latestPushEvent.kind)} className="text-[9px]">{latestPushEvent.kind}</Badge>
              <span>commit: <span className="font-mono">{String(pushPayload.commit ?? '—')}</span></span>
              {pushPayload.remote_ref ? <span>ref: <span className="font-mono">{String(pushPayload.remote_ref)}</span></span> : null}
              {pushPayload.mode ? <span>mode: {String(pushPayload.mode)}</span> : null}
              {Array.isArray(pushPayload.reasons) && pushPayload.reasons.length > 0 ? (
                <span className="text-danger">{pushPayload.reasons.map(String).join('; ')}</span>
              ) : null}
            </div>
          ) : null}
          {latestPushedEvent ? (
            <div className="flex flex-wrap items-center gap-2 text-[10px] text-fg-subtle">
              <span>{t('planning.revertTip')}</span>
              {revertingCommit === String(pushedPayload.commit ?? '') ? (
                <>
                  <input
                    className={`${inputClass} max-w-[260px]`}
                    value={revertReason}
                    placeholder={t('planning.revertReason')}
                    onChange={(event) => setRevertReason(event.target.value)}
                  />
                  <Button
                    size="sm"
                    variant="danger"
                    disabled={busy || !revertReason.trim()}
                    onClick={() => void revertPush()}
                  >
                    {t('planning.revertConfirm')}
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => { setRevertingCommit(null); setRevertReason('') }}>
                    {t('planning.cancel')}
                  </Button>
                </>
              ) : (
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy || !pushedPayload.commit}
                  onClick={() => {
                    setRevertingCommit(String(pushedPayload.commit ?? ''))
                    setRevertReason('')
                  }}
                >
                  <RotateCcw size={12} /> {t('planning.revertPush')}
                </Button>
              )}
            </div>
          ) : null}
        </div>

        {stageList.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border px-3 py-4 text-[12px] text-fg-subtle">
            {t('planning.noStages')}
          </p>
        ) : (
          <ul className="grid gap-3 lg:grid-cols-2">
            {stageList.map((stage) => {
              const activeProducer = stage.status === 'unlocked' || stage.status === 'in_progress' || stage.status === 'reworking'
              const canRecover = stage.status === 'escalated' || stage.status === 'rejected'
              const reviewList = stage.reviews ?? []
              const reportList = stage.verification_reports ?? []
              const threeRole = Boolean(stage.verifier_session_id)
              const roleGate = (r: { gate_role?: string }) => r.gate_role ?? 'verifier'
              const reviewerReview = threeRole
                ? [...reviewList].reverse().find((r) => roleGate(r) === 'reviewer')
                : undefined
              const verifierReview = threeRole
                ? [...reviewList].reverse().find((r) => roleGate(r) === 'verifier')
                : [...reviewList].slice(-1)[0]
              const latestReview = threeRole ? verifierReview : [...reviewList].slice(-1)[0]
              const reviewerReport = threeRole
                ? [...reportList].reverse().find((r) => roleGate(r) === 'reviewer')
                : undefined
              const latestVerification = threeRole
                ? [...reportList].reverse().find((r) => roleGate(r) === 'verifier')
                : [...reportList].slice(-1)[0]
              return (
                <li key={stage.stage_id} className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2 px-3 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2">
                      <span className="text-[10px] text-fg-subtle">#{stage.seq ?? '?'}</span>
                      <span className="truncate text-[12px] font-medium text-fg">{stage.title ?? stage.stage_id}</span>
                    </span>
                    <Badge variant={stageStatusTone(stage.status)} className="text-[10px]">{stage.status}</Badge>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-fg-subtle">
                    <Badge variant="neutral" className="text-[9px]">{t('planning.revision', { revision: stage.current_revision ?? 0 })}</Badge>
                    <span>{t('planning.attempt', { attempt: stage.attempt ?? 0, max: stage.max_rework ?? 0 })}</span>
                    <span>{t('planning.producer')}: {sessionLabel(stage.producer_session_id)}</span>
                    <span>{t('planning.reviewerA')}: {sessionLabel(stage.reviewer_session_id)}</span>
                    {stage.verifier_session_id ? (
                      <span data-testid={`stage-verifier-${stage.stage_id}`}>
                        {t('planning.verifierB')}: {sessionLabel(stage.verifier_session_id)}
                      </span>
                    ) : null}
                    {stage.substantive_change_required === false ? (
                      <Badge
                        variant="neutral"
                        data-testid={`stage-no-diff-${stage.stage_id}`}
                        className="text-[9px]"
                      >
                        {t('planning.noDiffStageBadge')}
                      </Badge>
                    ) : null}
                    {(() => {
                      const ids = [stage.producer_session_id, stage.reviewer_session_id, stage.verifier_session_id]
                        .filter((sid): sid is string => Boolean(sid))
                      return ids.length >= 2 && new Set(ids).size !== ids.length ? (
                        <Badge
                          variant="danger"
                          data-testid={`stage-role-conflict-${stage.stage_id}`}
                          className="text-[9px]"
                        >
                          {t('planning.roleConflict')}
                        </Badge>
                      ) : null
                    })()}
                  </div>
                  {stage.depends_on && stage.depends_on.length > 0 ? (
                    <p className="text-[10px] text-fg-subtle">{t('planning.depends')}: {stage.depends_on.join(', ')}</p>
                  ) : null}
                  {(stage.exit_criteria ?? []).length > 0 ? (
                    <ul className="list-disc pl-4 text-[11px] leading-relaxed text-fg-muted">
                      {(stage.exit_criteria ?? []).map((criterion, idx) => <li key={idx}>{criterion}</li>)}
                    </ul>
                  ) : null}
                  {(stage.artifacts ?? []).length > 0 ? (
                    <div className="rounded-md border border-border bg-surface-1 px-2.5 py-1.5">
                      <div className="text-[10px] font-medium text-fg-muted">{t('planning.submitArtifact')} ({stage.artifacts?.length})</div>
                      {(stage.artifacts ?? []).slice(-2).map((artifact) => (
                        <p key={`${artifact.revision}`} className="mt-0.5 text-[10px] text-fg-subtle">
                          rev {artifact.revision} · {artifact.ref || '—'} {artifact.summary ? `· ${artifact.summary}` : ''}
                        </p>
                      ))}
                    </div>
                  ) : null}
                  {threeRole && reviewerReview ? (
                    <p
                      data-testid={`stage-reviewer-review-${stage.stage_id}`}
                      className="rounded-md border border-border bg-surface-1 px-2.5 py-1.5 text-[10px] text-fg-muted"
                    >
                      {t('planning.reviewerA')} · {reviewerReview.decision} · rev {reviewerReview.revision}
                      {reviewerReview.actor ? ` · ${reviewerReview.actor}` : ''}
                      {reviewReason(reviewerReview.feedback) ? ` · ${reviewReason(reviewerReview.feedback)}` : ''}
                    </p>
                  ) : null}
                  {latestReview ? (
                    <p
                      data-testid={`stage-review-${stage.stage_id}`}
                      className="rounded-md border border-border bg-surface-1 px-2.5 py-1.5 text-[10px] text-fg-muted"
                    >
                      {threeRole ? `${t('planning.verifierB')} · ` : ''}
                      {latestReview.decision} · rev {latestReview.revision}
                      {latestReview.actor ? ` · ${latestReview.actor}` : ''}
                      {reviewReason(latestReview.feedback) ? ` · ${reviewReason(latestReview.feedback)}` : ''}
                    </p>
                  ) : null}
                  {(stage.baseline_paths ?? []).length > 0 ? (
                    <p className="text-[10px] text-fg-subtle">
                      {t('planning.baselinePaths')}: {(stage.baseline_paths ?? []).join(', ')}
                      {stage.baseline_commit ? ` @ ${stage.baseline_commit}` : ''}
                    </p>
                  ) : null}
                  {(stage.scope_paths ?? []).length > 0 || stage.trigger_intent_ref ? (
                    <p className="text-[10px] text-fg-subtle">
                      {t('planning.scopePaths')}: {(stage.scope_paths ?? []).join(', ') || '—'}
                      {stage.scope_limit ? ` · ${stage.scope_limit}` : ''}
                      {stage.trigger_intent_ref ? ` · intent_ref: ${stage.trigger_intent_ref}` : ''}
                    </p>
                  ) : null}
                  {threeRole && reviewerReport ? (
                    <div
                      data-testid={`stage-reviewer-report-${stage.stage_id}`}
                      className="rounded-md border border-border bg-surface-1 px-2.5 py-2 text-[10px] text-fg-muted"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium text-fg">{t('planning.reviewerReport')}</span>
                        <Badge variant={verificationDecisionTone(reviewerReport.decision)} className="text-[9px]">
                          {reviewerReport.decision ?? '—'}
                        </Badge>
                        <Badge variant={reviewerReport.objective_passed ? 'success' : 'danger'} className="text-[9px]">
                          {reviewerReport.objective_passed ? t('planning.objectivePassed') : t('planning.objectiveFailed')}
                        </Badge>
                        <span>rev {reviewerReport.revision ?? '?'}</span>
                        {reviewerReport.actor_session_id ? (
                          <span>{sessionLabel(reviewerReport.actor_session_id)}</span>
                        ) : null}
                        <span>checks: {(reviewerReport.checks ?? []).length}</span>
                      </div>
                      {reviewerReport.summary ? <p className="mt-1">{reviewerReport.summary}</p> : null}
                      {(reviewerReport.checks ?? []).length > 0 ? (
                        <ul className="mt-1 flex flex-col gap-0.5">
                          {(reviewerReport.checks ?? []).map((check, idx) => (
                            <li key={`${check.name ?? idx}`} className="flex flex-wrap items-center gap-1.5">
                              <span className="font-mono">{check.cmd || check.name}</span>
                              <Badge variant={check.exit_code === 0 ? 'success' : 'danger'} className="text-[9px]">
                                exit {check.exit_code}
                              </Badge>
                            </li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  ) : null}
                  {latestVerification ? (
                    <div className="rounded-md border border-border bg-surface-1 px-2.5 py-2 text-[10px] text-fg-muted">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium text-fg">
                          {threeRole ? t('planning.verifierReport') : t('planning.verificationReport')}
                        </span>
                        <Badge variant={verificationDecisionTone(latestVerification.decision)} className="text-[9px]">
                          {latestVerification.decision ?? '—'}
                        </Badge>
                        {threeRole ? null : (
                          <Badge variant={latestVerification.objective_passed ? 'success' : 'danger'} className="text-[9px]">
                            {latestVerification.objective_passed ? t('planning.objectivePassed') : t('planning.objectiveFailed')}
                          </Badge>
                        )}
                        <span>rev {latestVerification.revision ?? '?'}</span>
                        {latestVerification.requested_decision && latestVerification.requested_decision !== latestVerification.decision ? (
                          <span>{t('planning.requestedDecision')}: {latestVerification.requested_decision}</span>
                        ) : null}
                      </div>
                      {(latestVerification.causal_consistency || latestVerification.causal_passed !== undefined) ? (
                        <div className="mt-1.5 rounded border border-border px-1.5 py-1" data-testid="causal-consistency">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-medium text-fg-muted">{t('planning.causalConsistency')}</span>
                            <Badge
                              variant={(latestVerification.causal_passed ?? latestVerification.causal_consistency?.passed) ? 'success' : 'danger'}
                              className="text-[9px]"
                            >
                              {(latestVerification.causal_passed ?? latestVerification.causal_consistency?.passed)
                                ? t('planning.causalPassed')
                                : t('planning.causalFailed')}
                            </Badge>
                            {latestVerification.causal_consistency?.scope_checked === false ? (
                              <span>{t('planning.scopeUnchecked')}</span>
                            ) : null}
                          </div>
                          <ul className="mt-1 flex flex-col gap-1">
                            {(latestVerification.causal_consistency?.checks ?? []).map((check, idx) => (
                              <li key={`${check.name ?? idx}`} className="flex flex-col gap-0.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="font-mono text-fg">{check.name}</span>
                                  <Badge variant={check.source === 'rule' ? 'neutral' : 'info'} className="text-[9px]">
                                    {check.source === 'rule' ? t('planning.causalRule') : t('planning.causalLlm')}
                                  </Badge>
                                  <Badge variant={check.ok ? 'success' : 'danger'} className="text-[9px]">
                                    {check.ok ? t('planning.causalCheckOk') : t('planning.causalCheckFail')}
                                  </Badge>
                                </div>
                                {check.detail ? <div className="break-words text-fg-subtle">{check.detail}</div> : null}
                              </li>
                            ))}
                          </ul>
                          {(latestVerification.causal_consistency?.override_attempts ?? []).length > 0 ? (
                            <div className="mt-1 text-danger">
                              {t('planning.causalOverrides')}:{' '}
                              {(latestVerification.causal_consistency?.override_attempts ?? [])
                                .map((attempt) => attempt.check)
                                .filter(Boolean)
                                .join(', ')}
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                      {latestVerification.summary ? (
                        <p className="mt-1 text-fg-subtle">{latestVerification.summary}</p>
                      ) : null}
                      {(latestVerification.checks ?? []).length > 0 ? (
                        <div className="mt-1.5">
                          <div className="font-medium text-fg-muted">{t('planning.checks')}</div>
                          <ul className="mt-0.5 flex flex-col gap-1">
                            {(latestVerification.checks ?? []).map((check, idx) => (
                              <li key={`${check.name ?? check.cmd ?? idx}`} className="rounded border border-border px-1.5 py-1">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="font-mono text-fg">{check.name ?? 'check'}</span>
                                  <Badge variant={check.exit_code === 0 ? 'success' : 'danger'} className="text-[9px]">
                                    exit {check.exit_code ?? '?'}
                                  </Badge>
                                </div>
                                {check.cmd ? <div className="font-mono text-fg-subtle">{check.cmd}</div> : null}
                                {check.summary ? <div className="break-words">{check.summary}</div> : null}
                                {check.evidence ? <div className="break-all text-fg-subtle">{t('planning.evidence')}: {check.evidence}</div> : null}
                                {(check.changed_files ?? []).length > 0 ? (
                                  <div className="break-all text-danger">{check.changed_files?.join(', ')}</div>
                                ) : null}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                      {(latestVerification.suggestions ?? []).length > 0 ? (
                        <div className="mt-1.5">
                          <div className="font-medium text-fg-muted">{t('planning.suggestions')}</div>
                          <ul className="mt-0.5 list-disc pl-4">
                            {(latestVerification.suggestions ?? []).map((suggestion, idx) => (
                              <li key={idx} className="break-words">
                                <span className="text-fg">{suggestion.failed_criteria}</span>
                                {suggestion.reason ? ` · ${suggestion.reason}` : ''}
                                {suggestion.expected_change ? ` → ${suggestion.expected_change}` : ''}
                                {suggestion.scope_limit ? ` (${t('planning.scopeLimit')}: ${suggestion.scope_limit})` : ''}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                      {latestVerification.replay ? (
                        <div className="mt-1.5 text-fg-subtle">
                          <span className="font-medium text-fg-muted">{t('planning.replay')}: </span>
                          {latestVerification.replay.commit ? (
                            <span>{t('planning.replayCommit')}: <span className="font-mono">{latestVerification.replay.commit}</span> · </span>
                          ) : null}
                          {typeof latestVerification.replay.env?.verified_at === 'string' ? (
                            <span>{t('planning.verifiedAt')}: {String(latestVerification.replay.env.verified_at)} · </span>
                          ) : null}
                          {(latestVerification.replay.commands ?? []).length > 0 ? (
                            <span>{t('planning.replayCommands')}: <span className="font-mono">{(latestVerification.replay.commands ?? []).join(' ; ')}</span></span>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                  <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
                    {activeProducer ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={busy}
                        onClick={() => {
                          setArtifactStage(stage.stage_id)
                          setArtifactRef('')
                          setArtifactCommit('')
                          setArtifactIntentRef(stage.trigger_intent_ref ?? stage.trigger_event_id ?? '')
                          setArtifactChangedPaths('')
                          setArtifactSummary('')
                        }}
                      >
                        {t('planning.submitArtifact')}
                      </Button>
                    ) : null}
                    {stage.status === 'awaiting_review' || stage.status === 'awaiting_verification' ? (
                      <>
                        <Button size="sm" variant="default" disabled={busy} onClick={() => openDecision(stage, 'pass')}>
                          {t('planning.pass')}
                        </Button>
                        <Button size="sm" variant="secondary" disabled={busy} onClick={() => openDecision(stage, 'rework')}>
                          {t('planning.rework')}
                        </Button>
                        <Button size="sm" variant="danger-ghost" disabled={busy} onClick={() => openDecision(stage, 'reject')}>
                          {t('planning.rejectStage')}
                        </Button>
                      </>
                    ) : null}
                    {canRecover ? (
                      <Button
                        size="sm"
                        variant="default"
                        disabled={busy}
                        onClick={() => void run(() => api.resumeTaskStage(taskId, stage.stage_id, {}), t('planning.stageSaved'))}
                      >
                        <RotateCcw size={13} /> {t('planning.resume')}
                      </Button>
                    ) : null}
                  </div>
                </li>
              )
            })}
          </ul>
        )}

        <div className="border-t border-border pt-3">
          <div className="flex items-center gap-1.5 text-[11px] font-medium text-fg-muted">
            <Clock3 size={13} /> {t('planning.eventTimeline', { count: events.length })}
          </div>
          {events.length === 0 ? (
            <p className="mt-1 text-[11px] text-fg-subtle">{t('planning.noEvents')}</p>
          ) : (
            <ol className="mt-2 flex flex-col gap-1.5">
              {[...events].reverse().map((event) => (
                <li key={event.event_id ?? `${event.seq}`} className="flex items-start gap-2 text-[11px]">
                  <span className={`mt-1.5 size-2 shrink-0 rounded-full ${eventDotTone(event.kind, event)}`} />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-[10px] text-fg-subtle">#{event.seq}</span>
                      <Badge variant={eventTone(event.kind)} className="text-[9px]">{event.kind}</Badge>
                      {event.revision ? <Badge variant="neutral" className="text-[9px]">rev {event.revision}</Badge> : null}
                      <span className="text-[10px] text-fg-subtle">{event.actor_source ?? 'system'}{event.actor_session_id ? ` · ${sessionLabel(event.actor_session_id)}` : ''}</span>
                      <span className="text-[10px] text-fg-subtle">{event.created_at ? formatTime(event.created_at) : ''}</span>
                    </div>
                    <p className="mt-0.5 break-words text-[11px] leading-relaxed text-fg-muted">{eventSummary(event)}</p>
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>
      </Panel>

      <Dialog open={Boolean(artifactStage)} onOpenChange={(open) => { if (!open) setArtifactStage(null) }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t('planning.submitArtifact')}</DialogTitle>
            <DialogDescription>{artifactStage}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-2 px-5 py-4">
            <input
              className={inputClass}
              value={artifactRef}
              placeholder={t('planning.artifactRef')}
              onChange={(event) => setArtifactRef(event.target.value)}
            />
            <input
              className={inputClass}
              value={artifactCommit}
              placeholder={t('planning.artifactCommit')}
              onChange={(event) => setArtifactCommit(event.target.value)}
            />
            <input
              className={inputClass}
              value={artifactIntentRef}
              placeholder={t('planning.artifactIntentRef')}
              onChange={(event) => setArtifactIntentRef(event.target.value)}
            />
            <textarea
              className={`${inputClass} min-h-[56px] font-mono`}
              value={artifactChangedPaths}
              placeholder={t('planning.artifactChangedPaths')}
              onChange={(event) => setArtifactChangedPaths(event.target.value)}
            />
            <textarea
              className={`${inputClass} min-h-[92px]`}
              value={artifactSummary}
              placeholder={t('planning.artifactSummary')}
              onChange={(event) => setArtifactSummary(event.target.value)}
            />
            <div className="flex justify-end gap-2 pt-1">
              <Button size="sm" variant="ghost" onClick={() => setArtifactStage(null)}>{t('planning.cancel')}</Button>
              <Button size="sm" variant="default" disabled={busy || !artifactRef.trim()} onClick={() => void submitArtifact()}>
                {busy ? t('planning.busy') : t('planning.confirm')}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(decisionStage)} onOpenChange={(open) => { if (!open) setDecisionStage(null) }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t(`planning.${decision === 'pass' ? 'pass' : decision === 'rework' ? 'rework' : 'rejectStage'}`)}</DialogTitle>
            <DialogDescription>
              {decisionStage?.title ?? decisionStage?.stage_id} · {t('planning.revision', { revision: decisionStage?.current_revision ?? 0 })}
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-2 px-5 py-4">
            <textarea
              className={`${inputClass} min-h-[84px]`}
              value={feedback}
              placeholder={t('planning.feedback')}
              onChange={(event) => setFeedback(event.target.value)}
            />
            {decision === 'reject' ? (
              <>
                <label className="flex flex-col gap-1 text-[11px] text-fg-muted">
                  {t('planning.rollbackTo')}
                  <select className={inputClass} value={rollbackTo} onChange={(event) => setRollbackTo(event.target.value)}>
                    <option value="">—</option>
                    {stageList
                      .filter((candidate) => candidate.stage_id !== decisionStage?.stage_id)
                      .map((candidate) => (
                        <option key={candidate.stage_id} value={candidate.stage_id}>
                          #{candidate.seq} {candidate.title ?? candidate.stage_id}
                        </option>
                      ))}
                  </select>
                </label>
                <label className="flex items-center gap-2 text-[11px] text-fg-muted">
                  <input type="checkbox" checked={replan} onChange={(event) => setReplan(event.target.checked)} />
                  {t('planning.replan')}
                </label>
              </>
            ) : null}
            <div className="flex justify-end gap-2 pt-1">
              <Button size="sm" variant="ghost" onClick={() => setDecisionStage(null)}>{t('planning.cancel')}</Button>
              <Button size="sm" variant="default" disabled={busy} onClick={() => void submitDecision()}>
                {busy ? t('planning.busy') : t('planning.confirm')}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function PlanItemRow({
  item,
  t,
  locked,
  busy,
  onLock,
}: {
  item: PlanItem
  t: ReturnType<typeof useT>
  locked: boolean
  busy: boolean
  onLock: (next: boolean) => void
}) {
  return (
    <li className="rounded-lg border border-border bg-surface-2 px-3 py-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge variant={item.source === 'agent' ? 'accent' : 'success'} className="text-[10px]">
          {item.source === 'agent' ? t('planning.source.agent') : t('planning.source.human')}
        </Badge>
        <span className="text-[12px] font-medium text-fg">{item.title}</span>
        {item.revision && item.revision > 1 ? (
          <Badge variant="neutral" className="text-[9px]">{t('planning.revision', { revision: item.revision })}</Badge>
        ) : null}
        {item.status ? <Badge variant="neutral" className="text-[9px]">{item.status}</Badge> : null}
        {item.locked || locked ? <Lock size={11} className="text-warning" /> : null}
        {!locked && item.source === 'human' ? (
          <button
            type="button"
            disabled={busy}
            aria-label={item.locked ? t('planning.unlock') : t('planning.lock')}
            className="ml-auto text-fg-subtle hover:text-fg"
            onClick={() => onLock(!item.locked)}
          >
            {item.locked ? <Unlock size={12} /> : <Lock size={12} />}
          </button>
        ) : null}
      </div>
      {item.criteria ? <p className="mt-1 text-[11px] leading-relaxed text-fg-muted">{item.criteria}</p> : null}
      {item.source === 'agent' && item.reason ? (
        <p className="mt-1 text-[10px] text-fg-subtle">{t('planning.reason')}: {item.reason}{item.parent_item_id ? ` · parent ${item.parent_item_id}` : ''}</p>
      ) : null}
    </li>
  )
}

