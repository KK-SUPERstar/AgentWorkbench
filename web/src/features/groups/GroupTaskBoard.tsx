import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, ClipboardList, ListPlus, Pencil, PlayCircle } from 'lucide-react'
import { api } from '../../api/endpoints'
import { qk, useTask, useTaskPlan, useTaskStages } from '../../api/queries'
import { useT } from '../../lib/i18n'
import { useAppStore } from '../../stores/app'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import {
  buildGroupTaskRows,
  groupTaskStatusCounts,
  parseTaskList,
  type GroupTaskRow,
  type GroupTaskStatus,
} from './group-task-utils'

interface Props {
  taskId: string
  memberSessionIds: string[]
  sessionNameById: Map<string, string>
}

const STATUS_META: Record<GroupTaskStatus, { label: string; variant: 'success' | 'accent' | 'danger' | 'neutral' }> = {
  passed: { label: 'group.taskboard.status.passed', variant: 'success' },
  active: { label: 'group.taskboard.status.active', variant: 'accent' },
  blocked: { label: 'group.taskboard.status.blocked', variant: 'danger' },
  pending: { label: 'group.taskboard.status.pending', variant: 'neutral' },
}

export function GroupTaskBoard({ taskId, memberSessionIds, sessionNameById }: Props) {
  const t = useT()
  const queryClient = useQueryClient()
  const pushToast = useAppStore((state) => state.pushToast)
  const plan = useTaskPlan(taskId)
  const stagesQuery = useTaskStages(taskId)
  const task = useTask(taskId)

  const [collapsed, setCollapsed] = useState(false)
  const [text, setText] = useState('')
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const items = plan.data?.items ?? []
  const baseline = plan.data?.baseline ?? null
  const baselineUsable = Boolean(
    baseline && (baseline.approval_status ?? 'approved') === 'approved',
  )
  const stageData = stagesQuery.data
  const stages = stageData?.stages ?? []
  const rows = useMemo(() => buildGroupTaskRows(items, stages), [items, stages])
  const counts = useMemo(() => groupTaskStatusCounts(rows), [rows])
  const previewRows = useMemo<GroupTaskRow[]>(
    () => parseTaskList(text).map((item, index) => ({
      key: `preview-${index}`,
      seq: index + 1,
      title: item.title,
      criteria: item.criteria,
      result: item.criteria,
      status: 'pending',
    })),
    [text],
  )

  const sessionIds = useMemo(() => {
    const owner = task.data?.owner_session_id
    return Array.from(new Set([
      ...(owner ? [owner] : []),
      ...memberSessionIds.filter(Boolean),
    ]))
  }, [task.data?.owner_session_id, memberSessionIds])
  const producerDefault = task.data?.owner_session_id || sessionIds[0] || ''
  const reviewerDefault = sessionIds.find((sid) => sid !== producerDefault) || ''
  const verifierDefault = sessionIds.find(
    (sid) => sid !== producerDefault && sid !== reviewerDefault,
  ) || ''
  const [producerRole, setProducerRole] = useState(producerDefault)
  const [reviewerRole, setReviewerRole] = useState(reviewerDefault)
  const [verifierRole, setVerifierRole] = useState(verifierDefault)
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

  const sessionLabel = (sid?: string | null) => {
    if (!sid) return '—'
    return sessionNameById.get(sid) ?? '—'
  }

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: qk.taskPlan(taskId) }),
      queryClient.invalidateQueries({ queryKey: qk.taskStages(taskId) }),
      queryClient.invalidateQueries({ queryKey: qk.task(taskId) }),
      queryClient.invalidateQueries({ queryKey: ['tasks'] }),
      queryClient.invalidateQueries({ queryKey: qk.groups }),
    ])
  }

  async function saveBaseline() {
    const parsed = parseTaskList(text)
    if (parsed.length === 0) {
      setError(t('group.taskboard.empty'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      await api.setTaskPlanBaseline(taskId, { items: parsed })
      await refresh()
      setText('')
      setEditing(false)
      pushToast({ kind: 'success', title: t('group.taskboard.saved') })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function generateStages() {
    if (!canPlanStages) {
      setError(t('group.taskboard.needReviewer'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      await api.setTaskStages(taskId, {
        from_baseline: true,
        producer_session_id: producerRole,
        reviewer_session_id: reviewerRole,
        verifier_session_id: verifierRole,
      })
      await refresh()
      pushToast({ kind: 'success', title: t('group.taskboard.stagesSaved') })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  function startEdit() {
    setText(items
      .map((item) => (item.criteria ? `${item.title} | ${item.criteria}` : item.title))
      .join('\n'))
    setEditing(true)
    setError(null)
  }

  const hasStagePlan = Boolean(stageData?.has_stage_plan)
  const showEditor = editing || rows.length === 0
  const draftRows = showEditor ? previewRows : rows

  return (
    <section
      className="shrink-0 border-b border-border bg-surface-1/60 px-4 py-2.5"
      data-testid="group-task-board"
      aria-label={t('group.taskboard.title')}
    >
      <div className="mx-auto flex max-w-[960px] flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="flex items-center gap-1.5 text-[12px] font-semibold text-fg"
            onClick={() => setCollapsed((prev) => !prev)}
            aria-expanded={!collapsed}
          >
            {collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
            <ClipboardList size={14} />
            {t('group.taskboard.title')}
          </button>
          {rows.length > 0 ? (
            <span className="text-[10px] text-fg-subtle">
              {t('group.taskboard.summary', {
                passed: counts.passed,
                active: counts.active,
                pending: counts.pending,
                blocked: counts.blocked,
              })}
            </span>
          ) : null}
          {hasStagePlan ? (
            <Badge variant="success" className="text-[9px]">
              {t('group.taskboard.stagesPlanned')}
            </Badge>
          ) : null}
          {stageData?.stream_version ? (
            <span className="text-[10px] text-fg-subtle">
              {t('group.taskboard.stream', {
                version: stageData.stream_version,
                count: stageData.events?.length ?? 0,
              })}
            </span>
          ) : null}
          <span className="ml-auto flex items-center gap-1.5">
            {rows.length > 0 && !hasStagePlan && !editing ? (
              <>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onClick={startEdit}
                  data-testid="edit-group-task-list"
                >
                  <Pencil size={12} /> {t('group.taskboard.edit')}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy || !baselineUsable || !canPlanStages}
                  title={canPlanStages ? undefined : t('group.taskboard.needReviewer')}
                  onClick={() => void generateStages()}
                  data-testid="plan-group-task-stages"
                >
                  <PlayCircle size={12} /> {t('group.taskboard.planStages')}
                </Button>
              </>
            ) : null}
          </span>
        </div>
        {!collapsed ? (
          <>
            <p className="text-[10px] leading-relaxed text-fg-subtle">{t('group.taskboard.hint')}</p>
            {rows.length > 0 && !hasStagePlan && !editing ? (
              <div className="flex flex-wrap items-center gap-2 text-[10px] text-fg-subtle" data-testid="group-stage-roles">
                <label className="flex items-center gap-1">
                  <span>{t('planning.producer')}</span>
                  <select
                    aria-label={t('planning.producer')}
                    data-testid="group-stage-producer"
                    value={producerRole}
                    disabled={busy}
                    onChange={(event) => setProducerRole(event.target.value)}
                    className="rounded border border-border bg-surface-2 px-1 py-0.5 text-[10px] text-fg"
                  >
                    {sessionIds.map((sid) => <option key={sid} value={sid}>{sessionLabel(sid)}</option>)}
                  </select>
                </label>
                <label className="flex items-center gap-1">
                  <span>{t('planning.reviewerA')}</span>
                  <select
                    aria-label={t('planning.reviewerA')}
                    data-testid="group-stage-reviewer"
                    value={reviewerRole}
                    disabled={busy}
                    onChange={(event) => setReviewerRole(event.target.value)}
                    className="rounded border border-border bg-surface-2 px-1 py-0.5 text-[10px] text-fg"
                  >
                    {sessionIds.map((sid) => <option key={sid} value={sid}>{sessionLabel(sid)}</option>)}
                  </select>
                </label>
                <label className="flex items-center gap-1">
                  <span>{t('planning.verifierB')}</span>
                  <select
                    aria-label={t('planning.verifierB')}
                    data-testid="group-stage-verifier"
                    value={verifierRole}
                    disabled={busy}
                    onChange={(event) => setVerifierRole(event.target.value)}
                    className="rounded border border-border bg-surface-2 px-1 py-0.5 text-[10px] text-fg"
                  >
                    {sessionIds.map((sid) => <option key={sid} value={sid}>{sessionLabel(sid)}</option>)}
                  </select>
                </label>
              </div>
            ) : null}
            {error ? (
              <div
                role="alert"
                className="rounded-md border border-danger/40 bg-danger-dim px-2.5 py-1.5 text-[11px] text-danger"
              >
                {error}
              </div>
            ) : null}
            {showEditor ? (
              <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2/60 p-2.5">
                <label className="flex flex-col gap-1">
                  <span className="text-[10px] font-medium text-fg-muted">
                    {t('group.taskboard.pasteLabel')}
                  </span>
                  <textarea
                    value={text}
                    rows={4}
                    data-testid="group-task-paste"
                    aria-label={t('group.taskboard.pasteLabel')}
                    placeholder={t('group.taskboard.placeholder')}
                    onChange={(event) => setText(event.target.value)}
                    className="min-h-[88px] w-full resize-y rounded-md border border-border bg-surface-1 px-2.5 py-2 text-[12px] leading-relaxed text-fg placeholder:text-fg-subtle focus:border-[var(--border-focus)] focus:outline-none focus:ring-1 focus:ring-[var(--border-focus)]/40"
                    disabled={busy}
                  />
                </label>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[10px] text-fg-subtle">
                    {previewRows.length > 0
                      ? t('group.taskboard.parsed', { count: previewRows.length })
                      : t('group.taskboard.pasteHint')}
                  </span>
                  <div className="flex items-center gap-1.5">
                    {editing ? (
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => {
                          setEditing(false)
                          setText('')
                          setError(null)
                        }}
                      >
                        {t('group.taskboard.cancel')}
                      </Button>
                    ) : null}
                    <Button
                      size="sm"
                      variant="default"
                      disabled={busy || previewRows.length === 0}
                      onClick={() => void saveBaseline()}
                      data-testid="save-group-task-list"
                    >
                      <ListPlus size={12} /> {busy ? t('group.taskboard.saving') : t('group.taskboard.save')}
                    </Button>
                  </div>
                </div>
                {draftRows.length > 0 ? (
                  <TaskTable rows={draftRows} sessionLabel={sessionLabel} t={t} />
                ) : null}
              </div>
            ) : (
              <TaskTable rows={rows} sessionLabel={sessionLabel} t={t} />
            )}
            {hasStagePlan && !editing ? (
              <p className="text-[10px] text-fg-subtle">{t('group.taskboard.editHint')}</p>
            ) : null}
          </>
        ) : null}
      </div>
    </section>
  )
}

function TaskTable({
  rows,
  sessionLabel,
  t,
}: {
  rows: GroupTaskRow[]
  sessionLabel: (sid?: string | null) => string
  t: ReturnType<typeof useT>
}) {
  return (
    <div className="max-h-[280px] overflow-auto rounded-lg border border-border bg-surface-1">
      <table className="w-full min-w-[620px] border-collapse text-left text-[11px]">
        <thead className="sticky top-0 z-10 bg-surface-2 text-[10px] text-fg-subtle">
          <tr>
            <th className="w-10 border-b border-border px-2.5 py-1.5 font-medium">
              {t('group.taskboard.col.seq')}
            </th>
            <th className="min-w-[160px] border-b border-border px-2.5 py-1.5 font-medium">
              {t('group.taskboard.col.task')}
            </th>
            <th className="w-24 border-b border-border px-2.5 py-1.5 font-medium">
              {t('group.taskboard.col.status')}
            </th>
            <th className="min-w-[140px] border-b border-border px-2.5 py-1.5 font-medium">
              {t('group.taskboard.col.owner')}
            </th>
            <th className="min-w-[180px] border-b border-border px-2.5 py-1.5 font-medium">
              {t('group.taskboard.col.result')}
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const meta = STATUS_META[row.status]
            const owner = row.producerSessionId || row.reviewerSessionId || row.verifierSessionId
              ? [
                sessionLabel(row.producerSessionId),
                sessionLabel(row.reviewerSessionId),
                ...(row.verifierSessionId ? [sessionLabel(row.verifierSessionId)] : []),
              ].join(' → ')
              : '—'
            return (
              <tr key={row.key} data-status={row.status} className="border-b border-border/60 last:border-0">
                <td className="px-2.5 py-1.5 align-top text-fg-subtle">{row.seq}</td>
                <td className="px-2.5 py-1.5 align-top">
                  <div className="font-medium text-fg">{row.title}</div>
                  {row.criteria ? (
                    <div className="mt-0.5 line-clamp-2 text-[10px] text-fg-subtle">{row.criteria}</div>
                  ) : null}
                </td>
                <td className="px-2.5 py-1.5 align-top">
                  <Badge variant={meta.variant} className="text-[10px]" title={row.rawStageStatus}>
                    {t(meta.label)}
                  </Badge>
                </td>
                <td className="px-2.5 py-1.5 align-top text-fg-muted">{owner}</td>
                <td className="px-2.5 py-1.5 align-top text-fg-muted">
                  <span className="line-clamp-2">{row.result || '—'}</span>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}