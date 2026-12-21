import { useMemo, useState } from 'react'
import { ArrowRight, Plus, RotateCcw, Trash2 } from 'lucide-react'
import { api } from '../../api/endpoints'
import type { Session } from '../../api/types'
import { useT } from '../../lib/i18n'
import { Button } from '../../components/ui/button'
import { Checkbox } from '../../components/ui/checkbox'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog'
import { Field, Textarea } from '../../components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui/select'
import { sessionModelName } from './topology-utils'
import {
  BudgetFields,
  EMPTY_BUDGET_FIELDS,
  budgetPayload,
  type BudgetFieldValues,
} from './BudgetFields'

const MAX_DELIVERIES = [5, 10, 20, 50, 100]

export interface CollaborationDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  sessions: Session[]
  presetFrom?: string | null
  presetTo?: string | null
  onCreated: (collaborationId: string) => void
}

export function CollaborationDialog(props: CollaborationDialogProps) {
  // The builder only mounts while open, so its state re-seeds from the
  // presets each time the dialog opens (or the presets change).
  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      {props.open ? <Builder {...props} /> : null}
    </Dialog>
  )
}

function Builder({
  sessions,
  presetFrom,
  presetTo,
  onCreated,
  onOpenChange,
}: CollaborationDialogProps) {
  const t = useT()
  const ids = useMemo(() => sessions.map((session) => session.id), [sessions])
  const seed = useMemo(() => {
    const presetIds = [presetFrom, presetTo].filter(
      (id): id is string => Boolean(id && ids.includes(id)),
    )
    const selected = new Set<string>(presetIds)
    if (selected.size < 2 && ids[0]) selected.add(ids[0])
    if (selected.size < 2 && ids[1]) selected.add(ids[1])
    return [...selected]
  }, [ids, presetFrom, presetTo])

  const [members, setMembers] = useState<Set<string>>(() => new Set(seed))
  const [initiator, setInitiator] = useState(() => seed[0] ?? '')
  const [partner, setPartner] = useState(() => seed[1] ?? '')
  const [mode, setMode] = useState('relay')
  const [direction, setDirection] = useState<'one_way' | 'two_way'>('one_way')
  const [maxDeliveries, setMaxDeliveries] = useState(20)
  const [objective, setObjective] = useState('')
  const [budgetValues, setBudgetValues] = useState<BudgetFieldValues>(EMPTY_BUDGET_FIELDS)
  const [edges, setEdges] = useState<Array<[string, string]>>(() =>
    seed[0] && seed[1] && seed[0] !== seed[1] ? [[seed[0], seed[1]]] : [],
  )
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [edgeDialogOpen, setEdgeDialogOpen] = useState(false)
  const [edgeDraftFrom, setEdgeDraftFrom] = useState('')
  const [edgeDraftTo, setEdgeDraftTo] = useState('')

  const memberList = useMemo(() => sessions.filter((session) => members.has(session.id)), [sessions, members])
  const nameOf = (id: string) => sessions.find((session) => session.id === id)?.name ?? id

  const refreshEndpoints = () => {
    const selected = [...members]
    if (!selected.includes(initiator)) setInitiator(selected[0] ?? '')
    if (!selected.includes(partner) && selected.length > 1) {
      setPartner(selected.find((id) => id !== initiator) ?? selected[1])
    }
    if (initiator === partner && selected.length > 1) {
      setPartner(selected.find((id) => id !== initiator) ?? selected[1])
    }
    setEdges((current) => {
      if (!initiator || !partner || initiator === partner) return []
      const exists = current.some(([from, to]) => from === initiator && to === partner)
      return exists ? current : [...current, [initiator, partner]]
    })
  }

  const toggleMember = (id: string, checked: boolean) => {
    setMembers((current) => {
      const next = new Set(current)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
    refreshEndpoints()
  }

  const switchDirection = (next: 'one_way' | 'two_way') => {
    setDirection(next)
    setEdges((current) => {
      if (!initiator || !partner || initiator === partner) return current
      const pair: [string, string] = [initiator, partner]
      const mirrored: [string, string] = [partner, initiator]
      const has = (edge: [string, string]) =>
        current.some(([from, to]) => from === edge[0] && to === edge[1])
      const nextEdges = current.filter(([from, to]) => !(from === initiator && to === partner))
      if (!has(pair)) nextEdges.push(pair)
      if (next === 'two_way' && !has(mirrored)) nextEdges.push(mirrored)
      return nextEdges
    })
  }

  const submit = async () => {
    const memberIds = [...members]
    if (memberIds.length < 2) {
      setError(t('topology.dialog.needTwo'))
      return
    }
    if (!initiator || initiator === partner) {
      setError(t('topology.dialog.sameSession'))
      return
    }
    setBusy(true)
    setError(null)
    try {
      const budget = budgetPayload(budgetValues)
      const collab = await api.startCollaboration({
        member_session_ids: memberIds,
        initiator_session_id: initiator,
        partner_session_id: partner,
        mode,
        direction,
        objective: objective.trim(),
        max_deliveries: maxDeliveries,
        edges: edges.map(([from, to]) => ({ from, to })),
        ...(Object.keys(budget).length > 0 ? { budget } : {}),
      })
      onCreated(collab.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <DialogContent className="w-[min(860px,calc(100vw-32px))] max-h-[min(86vh,760px)]">
      <DialogHeader>
        <DialogTitle>{t('topology.dialog.title')}</DialogTitle>
        <DialogDescription>{t('topology.dialog.desc')}</DialogDescription>
      </DialogHeader>
      {error ? (
        <div className="mx-5 mt-2 rounded-md border border-danger/40 bg-danger-dim px-3 py-2 text-xs text-danger">
          {error}
        </div>
      ) : null}
      <DialogBody className="grid gap-4 lg:grid-cols-[250px_minmax(0,1fr)]">
        <div>
          <SectionLabel>{t('topology.dialog.members')}</SectionLabel>
          <div className="mt-1.5 max-h-[420px] overflow-y-auto pr-1">
            {sessions.length === 0 ? (
              <p className="text-xs text-fg-subtle">{t('topology.dialog.noSessions')}</p>
            ) : (
              sessions.map((session) => (
                <label
                  key={session.id}
                  className="flex cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 hover:bg-surface-2"
                >
                  <Checkbox
                    checked={members.has(session.id)}
                    onCheckedChange={(checked) => toggleMember(session.id, checked === true)}
                  />
                  <span className="min-w-0">
                    <span className="block truncate text-xs font-medium text-fg">{session.name}</span>
                    <span className="block truncate text-[10px] text-fg-subtle">
                      {session.status} · {sessionModelName(session)}
                    </span>
                  </span>
                </label>
              ))
            )}
          </div>
        </div>

        <div className="flex flex-col gap-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Select
              value={initiator || undefined}
              onValueChange={(value) => {
                setInitiator(value ?? '')
                refreshEndpoints()
              }}
            >
              <SelectTrigger aria-label={t('topology.dialog.initiator')}>
                <SelectValue placeholder={t('topology.dialog.initiator')} />
              </SelectTrigger>
              <SelectContent>
                {memberList.map((session) => (
                  <SelectItem key={session.id} value={session.id}>
                    {session.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={partner || undefined}
              onValueChange={(value) => {
                setPartner(value ?? '')
                refreshEndpoints()
              }}
            >
              <SelectTrigger aria-label={t('topology.dialog.partner')}>
                <SelectValue placeholder={t('topology.dialog.partner')} />
              </SelectTrigger>
              <SelectContent>
                {memberList.map((session) => (
                  <SelectItem key={session.id} value={session.id}>
                    {session.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <Select value={mode} onValueChange={(value) => setMode(value ?? 'relay')}>
              <SelectTrigger aria-label={t('topology.dialog.mode')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="relay">{t('topology.mode.relay')}</SelectItem>
                <SelectItem value="active">{t('topology.mode.active')}</SelectItem>
              </SelectContent>
            </Select>
            <Select
              value={direction}
              onValueChange={(value) => switchDirection((value ?? 'one_way') as 'one_way' | 'two_way')}
            >
              <SelectTrigger aria-label={t('topology.dialog.direction')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="one_way">{t('topology.direction.oneWay')}</SelectItem>
                <SelectItem value="two_way">{t('topology.direction.twoWay')}</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <Select
              value={String(maxDeliveries)}
              onValueChange={(value) => setMaxDeliveries(Number(value ?? 20))}
            >
              <SelectTrigger aria-label={t('topology.dialog.maxDeliveries')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {MAX_DELIVERIES.map((value) => (
                  <SelectItem key={value} value={String(value)}>
                    {value}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <BudgetFields values={budgetValues} onChange={setBudgetValues} />

          <Field label={t('topology.dialog.objective')} hint={t('topology.dialog.objectiveHint')}>
            <Textarea rows={3} value={objective} onChange={(event) => setObjective(event.target.value)} />
          </Field>

          <div>
            <div className="flex items-center justify-between">
              <SectionLabel>{t('topology.dialog.edges')}</SectionLabel>
              <div className="flex items-center gap-1">
                <Button size="sm" variant="ghost" onClick={() => switchDirection(direction)}>
                  <RotateCcw /> {t('topology.dialog.resetEdges')}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setEdgeDialogOpen(true)}>
                  <Plus /> {t('topology.dialog.addEdge')}
                </Button>
              </div>
            </div>
            <div className="mt-1.5 flex flex-col gap-1">
              {edges.length === 0 ? (
                <p className="text-xs text-fg-subtle">{t('topology.dialog.noEdges')}</p>
              ) : (
                edges.map(([from, to], index) => (
                  <div
                    key={`${from}-${to}-${index}`}
                    className="flex items-center gap-2 rounded-md border border-border bg-surface-2 px-2.5 py-1.5"
                  >
                    <ArrowRight size={13} className="shrink-0 text-fg-subtle" />
                    <span className="min-w-0 flex-1 truncate text-xs text-fg">
                      {nameOf(from)} → {nameOf(to)}
                    </span>
                    <button
                      type="button"
                      onClick={() => setEdges((current) => current.filter((_, i) => i !== index))}
                      className="shrink-0 rounded p-1 text-fg-subtle hover:bg-surface-3 hover:text-danger"
                      aria-label={t('topology.dialog.removeEdge')}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      </DialogBody>
      <DialogFooter>
        <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={busy}>
          {t('topology.dialog.cancel')}
        </Button>
        <Button onClick={submit} disabled={busy}>
          {busy ? t('topology.dialog.starting') : t('topology.dialog.start')}
        </Button>
      </DialogFooter>

      <Dialog open={edgeDialogOpen} onOpenChange={setEdgeDialogOpen}>
        <DialogContent className="w-[min(420px,calc(100vw-32px))]">
          <DialogHeader>
            <DialogTitle>{t('topology.dialog.addEdge')}</DialogTitle>
          </DialogHeader>
          <DialogBody className="grid gap-3">
            <Select value={edgeDraftFrom} onValueChange={(value) => setEdgeDraftFrom(value ?? '')}>
              <SelectTrigger aria-label={t('topology.dialog.edgeFrom')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {sessions.map((session) => (
                  <SelectItem key={session.id} value={session.id}>
                    {session.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select value={edgeDraftTo} onValueChange={(value) => setEdgeDraftTo(value ?? '')}>
              <SelectTrigger aria-label={t('topology.dialog.edgeTo')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {sessions.map((session) => (
                  <SelectItem key={session.id} value={session.id}>
                    {session.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </DialogBody>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setEdgeDialogOpen(false)}>
              {t('topology.dialog.cancel')}
            </Button>
            <Button
              onClick={() => {
                if (edgeDraftFrom && edgeDraftTo && edgeDraftFrom !== edgeDraftTo) {
                  setEdges((current) => [...current, [edgeDraftFrom, edgeDraftTo]])
                  setEdgeDialogOpen(false)
                } else {
                  setError(t('topology.dialog.sameSession'))
                }
              }}
            >
              {t('topology.dialog.add')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </DialogContent>
  )
}

function SectionLabel({ children }: { children: React.ReactNode }) {
  return <h3 className="text-xs font-semibold text-fg">{children}</h3>
}
