import { useMemo, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import {
  qk,
  useMemoryAudit,
  useMemoryArchives,
  useMemoryEntries,
  useMemoryFiles,
  useMemoryMembers,
  useMemoryGrants,
  useMemoryArchiveImportTargets,
  useMemoryScopes,
  useMemorySettings,
  useMemorySpaces,
  useSessions,
} from '../../api/queries'
import type { MemorySpace } from '../../api/types'
import { useT } from '../../lib/i18n'
import { isMemorySpaceArchived as isArchivedSpace } from './memory-utils'
import { cn } from '../../lib/utils'
import { Button } from '../../components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog'
import { Field, Input, Textarea } from '../../components/ui/input'
import { Badge } from '../../components/ui/badge'
import { Switch } from '../../components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../../components/ui/tabs'
import { ConfirmDialog } from '../groups/ConfirmDialog'

export function MemoryPage() {
  const t = useT()
  return (
    <div className="flex h-full flex-col">
      <header className="border-b border-border px-[var(--page-pad)] py-3">
        <h1 className="truncate text-[var(--font-size-2xl)] font-semibold tracking-[-0.01em] text-fg">
          {t('memory.title')}
        </h1>
        <p className="mt-0.5 text-[var(--font-size-sm)] text-fg-muted">{t('memory.hint')}</p>
      </header>
      <Tabs defaultValue="spaces" className="flex min-h-0 flex-1 flex-col gap-3 px-[var(--page-pad)] py-3">
        <TabsList>
          <TabsTrigger value="spaces">{t('memory.tab.spaces')}</TabsTrigger>
          <TabsTrigger value="grants">{t('memory.tab.grants')}</TabsTrigger>
          <TabsTrigger value="audit">{t('memory.tab.audit')}</TabsTrigger>
          <TabsTrigger value="files">{t('memory.tab.files')}</TabsTrigger>
          <TabsTrigger value="settings">{t('memory.tab.settings')}</TabsTrigger>
        </TabsList>
        <TabsContent value="spaces" className="min-h-0 flex-1">
          <SpacesTab />
        </TabsContent>
        <TabsContent value="grants" className="min-h-0 flex-1">
          <GrantsTab />
        </TabsContent>
        <TabsContent value="audit" className="min-h-0 flex-1">
          <AuditTab />
        </TabsContent>
        <TabsContent value="files" className="min-h-0 flex-1">
          <FilesTab />
        </TabsContent>
        <TabsContent value="settings" className="min-h-0 flex-1">
          <SettingsTab />
        </TabsContent>
      </Tabs>
    </div>
  )
}

function kindLabel(t: ReturnType<typeof useT>, kind: string): string {
  switch (kind) {
    case 'session':
      return t('memory.kind.session')
    case 'workgroup':
      return t('memory.kind.workgroup')
    case 'project':
      return t('memory.kind.project')
    default:
      return kind
  }
}

function SpacesTab() {
  const t = useT()
  const queryClient = useQueryClient()
  const [kindFilter, setKindFilter] = useState<'all' | 'session' | 'workgroup' | 'project'>('all')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [entryKind, setEntryKind] = useState<'all' | string>('all')
  const [ensureOpen, setEnsureOpen] = useState(false)
  const [ensureKind, setEnsureKind] = useState<'session' | 'workgroup' | 'project'>('session')
  const [ensureOwner, setEnsureOwner] = useState('')
  const [entryDialog, setEntryDialog] = useState<{ open: boolean; entryId: string | null }>({
    open: false,
    entryId: null,
  })
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [inheritOpen, setInheritOpen] = useState(false)
  const [memberSessionId, setMemberSessionId] = useState('')
  const [memberBusy, setMemberBusy] = useState(false)
  const [globalOpen, setGlobalOpen] = useState(false)

  const spaces = useMemorySpaces(kindFilter === 'all' ? undefined : kindFilter)
  const sessions = useSessions(true)
  const entries = useMemoryEntries(selectedId, search)
  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: qk.memorySpaces(kindFilter) })
    if (selectedId) {
      await queryClient.invalidateQueries({ queryKey: qk.memoryEntries(selectedId, search) })
    }
  }

  const rows = useMemo(() => spaces.data ?? [], [spaces.data])
  const selected = useMemo(
    () => rows.find((space) => space.id === selectedId) ?? null,
    [rows, selectedId],
  )
  const members = useMemoryMembers(selected?.kind === 'workgroup' ? selected.id : null)
  const entryRows = useMemo(
    () => (entries.data ?? []).filter((entry) => entryKind === 'all' || entry.kind === entryKind),
    [entries.data, entryKind],
  )

  const ensure = async () => {
    const owner = ensureOwner.trim()
    if (ensureKind === 'session' && !owner) return
    const space = await api.ensureMemorySpace(
      ensureKind === 'session' ? { kind: 'session', owner_id: owner } : { kind: ensureKind },
    )
    setEnsureOpen(false)
    setEnsureOwner('')
    await queryClient.invalidateQueries({ queryKey: qk.memorySpaces(kindFilter) })
    setSelectedId(space.id)
  }

  const removeEntry = async (entryId: string) => {
    await api.deleteMemoryEntry(entryId, false)
    await refresh()
  }

  const archiveSpace = async () => {
    if (!selectedId) return
    await api.archiveMemorySpace(selectedId)
    setArchiveOpen(false)
    await queryClient.invalidateQueries({ queryKey: ['memory-spaces'] })
    await queryClient.invalidateQueries({ queryKey: qk.memoryGrants })
  }

  const addMember = async () => {
    if (!selected || !memberSessionId || memberBusy) return
    setMemberBusy(true)
    try {
      await api.addMemoryMember(selected.id, memberSessionId)
      setMemberSessionId('')
      await queryClient.invalidateQueries({ queryKey: qk.memoryMembers(selected.id) })
    } finally {
      setMemberBusy(false)
    }
  }

  const removeMember = async (sessionId: string) => {
    if (!selected) return
    await api.removeMemoryMember(selected.id, sessionId)
    await queryClient.invalidateQueries({ queryKey: qk.memoryMembers(selected.id) })
  }

  const saveEntry = async (
    entryId: string | null,
    content: string,
    title: string,
    kind: string,
  ) => {
    const body: Record<string, unknown> = {
      space_id: selectedId,
      content,
      kind: kind || undefined,
      // 会话空间的写入需要会话身份；后端据此做授权与审计。
      actor_session_id: selected?.kind === 'session' ? selected.owner_id : undefined,
    }
    if (title.trim()) body.title = title.trim()
    if (entryId) body.id = entryId
    await api.upsertMemoryEntry(body)
    setEntryDialog({ open: false, entryId: null })
    await refresh()
  }

  return (
    <div className="flex min-h-[420px] gap-3">
      <section className="flex w-2/5 shrink-0 flex-col gap-2 overflow-y-auto">
        <div className="flex flex-wrap items-center gap-2">
          <Select
            value={kindFilter}
            onValueChange={(value) => setKindFilter((value ?? 'all') as typeof kindFilter)}
          >
            <SelectTrigger className="w-[130px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t('memory.filterAll')}</SelectItem>
              <SelectItem value="session">{t('memory.kind.session')}</SelectItem>
              <SelectItem value="workgroup">{t('memory.kind.workgroup')}</SelectItem>
              <SelectItem value="project">{t('memory.kind.project')}</SelectItem>
            </SelectContent>
          </Select>
          <Button size="sm" variant="ghost" onClick={() => setGlobalOpen(true)}>
            {t('memory.globalSearch')}
          </Button>
          <Button size="sm" variant="secondary" onClick={() => setEnsureOpen(true)}>
            <Plus /> {t('memory.ensure')}
          </Button>
        </div>
        {rows.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-fg-subtle">
            {t('memory.noSpaces')}
          </p>
        ) : (
          rows.map((space) => (
            <button
              key={space.id}
              type="button"
              onClick={() => setSelectedId(space.id)}
              className={cn(
                'rounded-lg border px-3 py-2 text-left transition-colors',
                space.id === selectedId
                  ? 'border-[var(--accent-border)] bg-accent-dim'
                  : 'border-border bg-surface-1 hover:border-border-strong',
              )}
            >
              <span className="block truncate text-xs font-medium text-fg">
                {space.name ?? space.id}
              </span>
              <span className="block truncate text-[10px] text-fg-subtle">
                {kindLabel(t, space.kind)} · {t('memory.entries', { count: space.entry_count ?? 0 })}
                {isArchivedSpace(space) ? ` · ${t('memory.archived')}` : ''}
              </span>
            </button>
          ))
        )}
      </section>

      <section className="panel flex min-w-0 flex-1 flex-col gap-2 overflow-y-auto p-4">
        {selected ? (
          <div className="contents">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-fg">{String(selected.name ?? selected.id)}</h2>
                <p className="font-mono text-[10px] text-fg-subtle">{selected.id}</p>
              </div>
              <div className="flex items-center gap-1.5">
                {isArchivedSpace(selected) ? <Badge variant="neutral">{t('memory.archived')}</Badge> : null}
                <Button size="sm" variant="secondary" onClick={() => setInheritOpen(true)}>
                  {t('memory.inherit')}
                </Button>
                {!isArchivedSpace(selected) ? (
                  <Button size="sm" variant="danger-ghost" onClick={() => setArchiveOpen(true)}>
                    {t('memory.archive')}
                  </Button>
                ) : null}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                className="h-8 max-w-[220px]"
                placeholder={t('memory.searchPlaceholder')}
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
              <Select value={entryKind} onValueChange={(value) => setEntryKind(value ?? 'all')}>
                <SelectTrigger className="w-[120px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t('memory.filterAll')}</SelectItem>
                  <SelectItem value="note">{t('memory.kind.note')}</SelectItem>
                  <SelectItem value="fact">{t('memory.kind.fact')}</SelectItem>
                  <SelectItem value="decision">{t('memory.kind.decision')}</SelectItem>
                </SelectContent>
              </Select>
              <Button size="sm" onClick={() => setEntryDialog({ open: true, entryId: null })}>
                <Plus size={13} /> {t('memory.addEntry')}
              </Button>
            </div>
            {entryRows.length === 0 ? (
              <p className="text-xs text-fg-subtle">{t('memory.noEntries')}</p>
            ) : (
              <div className="flex flex-col gap-1.5">
                {entryRows.map((entry) => (
                  <div key={entry.id} className="rounded-lg border border-border bg-surface-1 p-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <span className="block truncate text-xs font-medium text-fg">
                          {String(entry.title ?? entry.id)}
                        </span>
                        <span className="mt-0.5 block whitespace-pre-wrap text-[11px] leading-relaxed text-fg-subtle">
                          {String(entry.content)}
                        </span>
                      </div>
                      <div className="flex shrink-0 items-center gap-1">
                        {entry.deleted ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => api.restoreMemoryEntry(entry.id).then(refresh)}
                          >
                            {t('memory.restore')}
                          </Button>
                        ) : null}
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setEntryDialog({ open: true, entryId: entry.id })}
                        >
                          {t('memory.edit')}
                        </Button>
                        <Button
                          size="sm"
                          variant="danger-ghost"
                          onClick={() => void removeEntry(entry.id)}
                        >
                          <Trash2 size={13} />
                        </Button>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
            {selected.kind === 'workgroup' ? (
              <div className="mt-2 flex flex-col gap-2 rounded-lg border border-border bg-surface-1 p-3">
                <h3 className="text-xs font-semibold text-fg">{t('memory.membersTitle')}</h3>
                {(members.data ?? []).filter((m) => !m.removed_at).length === 0 ? (
                  <p className="text-[11px] text-fg-subtle">{t('memory.noMembers')}</p>
                ) : (
                  (members.data ?? [])
                    .filter((m) => !m.removed_at)
                    .map((m) => {
                      const sid = String(m.session_id ?? '')
                      return (
                        <div key={sid} className="flex items-center justify-between gap-2 text-[11px]">
                          <span className="truncate text-fg">
                            {sessionOptionsName(sessions.data ?? [], sid)} · {String(m.role ?? 'member')}
                          </span>
                          <Button size="sm" variant="danger-ghost" onClick={() => void removeMember(sid)}>
                            <Trash2 size={12} />
                          </Button>
                        </div>
                      )
                    })
                )}
                <div className="flex items-center gap-2">
                  <Select value={memberSessionId || undefined} onValueChange={setMemberSessionId}>
                    <SelectTrigger className="h-8 flex-1">
                      <SelectValue placeholder={t('memory.addMemberPlaceholder')} />
                    </SelectTrigger>
                    <SelectContent>
                      {(sessions.data ?? [])
                        .filter((session) => !(members.data ?? []).some((m) => m.session_id === session.id && !m.removed_at))
                        .map((session) => (
                          <SelectItem key={session.id} value={session.id}>{session.name}</SelectItem>
                        ))}
                    </SelectContent>
                  </Select>
                  <Button size="sm" disabled={!memberSessionId || memberBusy} onClick={() => void addMember()}>
                    {t('memory.addMember')}
                  </Button>
                </div>
              </div>
            ) : null}
          </div>
        ) : (
          <p className="text-xs text-fg-subtle">{t('memory.selectSpace')}</p>
        )}
      </section>

      <Dialog open={ensureOpen} onOpenChange={setEnsureOpen}>
        <DialogContent className="w-[min(440px,calc(100vw-32px))]">
          <DialogHeader>
            <DialogTitle>{t('memory.ensureTitle')}</DialogTitle>
            <DialogDescription>{t('memory.ensureDesc')}</DialogDescription>
          </DialogHeader>
          <DialogBody className="grid gap-3">
            <Field label={t('memory.ensureKind')}>
              <Select
                value={ensureKind}
                onValueChange={(value) => setEnsureKind((value ?? 'session') as typeof ensureKind)}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="session">{t('memory.kind.session')}</SelectItem>
                  <SelectItem value="workgroup">{t('memory.kind.workgroup')}</SelectItem>
                  <SelectItem value="project">{t('memory.kind.project')}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            {ensureKind === 'session' ? (
              <Field label={t('memory.ensureOwner')}>
                <Select value={ensureOwner || undefined} onValueChange={setEnsureOwner}>
                  <SelectTrigger>
                    <SelectValue placeholder={t('memory.ensureOwnerPlaceholder')} />
                  </SelectTrigger>
                  <SelectContent>
                    {(sessions.data ?? []).map((session) => (
                      <SelectItem key={session.id} value={session.id}>
                        {session.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            ) : null}
          </DialogBody>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setEnsureOpen(false)}>
              {t('memory.dialog.cancel')}
            </Button>
            <Button onClick={() => void ensure()}>{t('memory.dialog.confirm')}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <GlobalSearchDialog open={globalOpen} onClose={() => setGlobalOpen(false)} />

      <ConfirmDialog
        open={archiveOpen}
        title={t('memory.archiveTitle')}
        description={t('memory.archiveDesc')}
        confirmLabel={t('memory.archive')}
        busy={false}
        onConfirm={() => void archiveSpace()}
        onOpenChange={(open) => { if (!open) setArchiveOpen(false) }}
      />

      <InheritDialog
        open={inheritOpen}
        fromSpace={selected}
        spaces={rows}
        onClose={() => setInheritOpen(false)}
        onDone={async () => {
          setInheritOpen(false)
          await refresh()
        }}
      />

      <EntryDialog
        open={entryDialog.open}
        entryId={entryDialog.entryId}
        onClose={() => setEntryDialog({ open: false, entryId: null })}
        onSave={(content, title, kind) => void saveEntry(entryDialog.entryId, content, title, kind)}
      />
    </div>
  )
}

function GlobalSearchDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const t = useT()
  const [query, setQuery] = useState('')
  const [spaceKind, setSpaceKind] = useState('all')
  const [rows, setRows] = useState<Array<Record<string, unknown>>>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const search = async () => {
    if (!query.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      const result = await api.searchMemory(query.trim(), spaceKind === 'all' ? undefined : spaceKind)
      setRows((result.items ?? []) as Array<Record<string, unknown>>)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(value) => { if (!value) onClose() }}>
      <DialogContent className="w-[min(560px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>{t('memory.globalSearchTitle')}</DialogTitle>
          <DialogDescription>{t('memory.globalSearchDesc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          {error ? <p className="text-[11px] text-danger">{error}</p> : null}
          <div className="flex flex-wrap items-end gap-2">
            <Field label={t('memory.globalSearchQuery')}>
              <Input
                autoFocus
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') void search() }}
              />
            </Field>
            <Field label={t('memory.globalSearchKind')}>
              <Select value={spaceKind} onValueChange={setSpaceKind}>
                <SelectTrigger className="w-[130px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t('memory.filterAll')}</SelectItem>
                  <SelectItem value="session">{t('memory.kind.session')}</SelectItem>
                  <SelectItem value="workgroup">{t('memory.kind.workgroup')}</SelectItem>
                  <SelectItem value="project">{t('memory.kind.project')}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Button size="sm" disabled={!query.trim() || busy} onClick={() => void search()}>
              {t('memory.globalSearchAction')}
            </Button>
          </div>
          <div className="flex max-h-[260px] flex-col gap-1.5 overflow-y-auto">
            {rows.length === 0 ? (
              <p className="text-[11px] text-fg-subtle">{t('memory.globalSearchEmpty')}</p>
            ) : (
              rows.map((row, index) => (
                <div key={String(row.id ?? index)} className="rounded-md border border-border bg-surface-1 px-2.5 py-2">
                  <p className="text-xs font-medium text-fg">{String(row.title ?? row.id ?? '')}</p>
                  <p className="mt-0.5 whitespace-pre-wrap text-[11px] text-fg-subtle">{String(row.content ?? '')}</p>
                  <p className="mt-1 font-mono text-[10px] text-fg-subtle">{String(row.space_id ?? '')}</p>
                </div>
              ))
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>{t('memory.dialog.cancel')}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function sessionOptionsName(sessions: Array<{ id: string; name: string }>, id: string): string {
  return sessions.find((session) => session.id === id)?.name ?? id
}

function InheritDialog({
  open,
  fromSpace,
  spaces,
  onClose,
  onDone,
}: {
  open: boolean
  fromSpace: MemorySpace | null
  spaces: MemorySpace[]
  onClose: () => void
  onDone: () => void | Promise<void>
}) {
  const t = useT()
  const [toSpace, setToSpace] = useState('')
  const [mode, setMode] = useState('inherit')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const targets = spaces.filter((space) => space.id !== fromSpace?.id && !isArchivedSpace(space))

  const submit = async () => {
    if (!fromSpace || !toSpace || busy) return
    setBusy(true)
    setError(null)
    try {
      await api.inheritMemory(fromSpace.id, {
        from_space: fromSpace.id,
        to_space: toSpace,
        mode,
      })
      setToSpace('')
      await onDone()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(value) => { if (!value && !busy) onClose() }}>
      <DialogContent className="w-[min(460px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>{t('memory.inheritTitle')}</DialogTitle>
          <DialogDescription>{t('memory.inheritDesc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          {error ? <p className="text-[11px] text-danger">{error}</p> : null}
          <Field label={t('memory.inheritSource')}>
            <Input value={fromSpace?.name ?? fromSpace?.id ?? ''} disabled />
          </Field>
          <Field label={t('memory.inheritTarget')}>
            <Select value={toSpace || undefined} onValueChange={setToSpace}>
              <SelectTrigger>
                <SelectValue placeholder={t('memory.inheritTargetPlaceholder')} />
              </SelectTrigger>
              <SelectContent>
                {targets.map((space) => (
                  <SelectItem key={space.id} value={space.id}>{space.name ?? space.id}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t('memory.inheritMode')}>
            <Select value={mode} onValueChange={setMode}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="inherit">{t('memory.mode.inherit')}</SelectItem>
                <SelectItem value="merge">{t('memory.mode.merge')}</SelectItem>
                <SelectItem value="transfer">{t('memory.mode.transfer')}</SelectItem>
              </SelectContent>
            </Select>
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            {t('memory.dialog.cancel')}
          </Button>
          <Button disabled={!toSpace || busy} onClick={() => void submit()}>
            {busy ? t('memory.dialog.saving') : t('memory.dialog.confirm')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function EntryDialog({
  open,
  entryId,
  onClose,
  onSave,
}: {
  open: boolean
  entryId: string | null
  onClose: () => void
  onSave: (content: string, title: string, kind: string) => void
}) {
  const t = useT()
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [kind, setKind] = useState('note')

  return (
    <Dialog open={open} onOpenChange={(value) => { if (!value) onClose() }}>
      <DialogContent className="w-[min(520px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>{entryId ? t('memory.editEntry') : t('memory.addEntry')}</DialogTitle>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          <Field label={t('memory.entryTitle')}>
            <Input
              value={title}
              placeholder={t('memory.entryTitle')}
              onChange={(e) => setTitle(e.target.value)}
            />
          </Field>
          <Field label={t('memory.entryKind')}>
            <Select value={kind} onValueChange={setKind}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="note">{t('memory.kind.note')}</SelectItem>
                <SelectItem value="fact">{t('memory.kind.fact')}</SelectItem>
                <SelectItem value="decision">{t('memory.kind.decision')}</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label={t('memory.entryContent')}>
            <Textarea
              rows={6}
              value={content}
              placeholder={t('memory.entryContent')}
              onChange={(e) => setContent(e.target.value)}
            />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            {t('memory.dialog.cancel')}
          </Button>
          <Button onClick={() => onSave(content, title, kind)} disabled={!content.trim()}>
            {t('memory.dialog.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function GrantsTab() {
  const t = useT()
  const queryClient = useQueryClient()
  const grants = useMemoryGrants()
  const spaces = useMemorySpaces()
  const sessions = useSessions(true)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [pruneBusy, setPruneBusy] = useState(false)

  const rows = grants.data ?? []
  const spaceOptions = spaces.data ?? []
  const sessionOptions = sessions.data ?? []

  const grant = async (
    spaceId: string,
    sessionId: string,
    permission: string,
    mode: string,
    ttlSeconds?: number,
  ) => {
    await api.grantMemory({
      space_id: spaceId,
      session_id: sessionId,
      permission,
      mode,
      ...(mode === 'timed' ? { ttl_seconds: ttlSeconds } : {}),
    })
    setDialogOpen(false)
    await queryClient.invalidateQueries({ queryKey: qk.memoryGrants })
  }

  const prune = async () => {
    setPruneBusy(true)
    try {
      await api.pruneMemoryGrants()
      await queryClient.invalidateQueries({ queryKey: qk.memoryGrants })
    } finally {
      setPruneBusy(false)
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <p className="text-xs text-fg-subtle">{t('memory.grantsCount', { count: rows.length })}</p>
        <div className="flex items-center gap-1.5">
          <Button size="sm" variant="ghost" disabled={pruneBusy} onClick={() => void prune()}>
            {t('memory.pruneGrants')}
          </Button>
          <Button size="sm" onClick={() => setDialogOpen(true)}>
            <Plus /> {t('memory.grant')}
          </Button>
        </div>
      </div>
      {rows.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-fg-subtle">
          {t('memory.noGrants')}
        </p>
      ) : (
        rows.map((grantRow) => (
          <div
            key={grantRow.id}
            className="flex items-center gap-3 rounded-lg border border-border bg-surface-1 px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium text-fg">
                {sessionOptions.find((session) => session.id === grantRow.session_id)?.name ?? grantRow.session_id}
              </span>
              <span className="block truncate text-[10px] text-fg-subtle">
                {spaceOptions.find((space) => space.id === grantRow.space_id)?.name ?? grantRow.space_id}
                {' · '}
                {grantRow.permission} · {grantRow.mode}
                {grantRow.revoked ? ` · ${t('memory.revoked')}` : ''}
              </span>
            </div>
            {!grantRow.revoked ? (
              <Button
                size="sm"
                variant="danger-ghost"
                onClick={() =>
                  api
                    .revokeMemoryGrant(grantRow.id)
                    .then(() => queryClient.invalidateQueries({ queryKey: qk.memoryGrants }))
                }
              >
                {t('memory.revoke')}
              </Button>
            ) : null}
          </div>
        ))
      )}

      <GrantDialog
        open={dialogOpen}
        spaceOptions={spaceOptions}
        sessionOptions={sessionOptions}
        onClose={() => setDialogOpen(false)}
        onConfirm={(spaceId, sessionId, permission, mode, ttlSeconds) =>
          void grant(spaceId, sessionId, permission, mode, ttlSeconds)
        }
      />
    </div>
  )
}

function GrantDialog({
  open,
  spaceOptions,
  sessionOptions,
  onClose,
  onConfirm,
}: {
  open: boolean
  spaceOptions: Array<{ id: string; name?: string }>
  sessionOptions: Array<{ id: string; name: string }>
  onClose: () => void
  onConfirm: (spaceId: string, sessionId: string, permission: string, mode: string, ttlSeconds?: number) => void
}) {
  const t = useT()
  const [spaceId, setSpaceId] = useState('')
  const [sessionId, setSessionId] = useState('')
  const [permission, setPermission] = useState('read')
  const [mode, setMode] = useState('persistent')
  const [ttlSeconds, setTtlSeconds] = useState('3600')

  return (
    <Dialog open={open} onOpenChange={(value) => { if (!value) onClose() }}>
      <DialogContent className="w-[min(460px,calc(100vw-32px))]">
        <DialogHeader>
          <DialogTitle>{t('memory.grantTitle')}</DialogTitle>
          <DialogDescription>{t('memory.grantDesc')}</DialogDescription>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          <Field label={t('memory.grantSpace')}>
            <Select value={spaceId || undefined} onValueChange={setSpaceId}>
              <SelectTrigger>
                <SelectValue placeholder={t('memory.grantSpacePlaceholder')} />
              </SelectTrigger>
              <SelectContent>
                {spaceOptions.map((space) => (
                  <SelectItem key={space.id} value={space.id}>
                    {space.name ?? space.id}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t('memory.grantSession')}>
            <Select value={sessionId || undefined} onValueChange={setSessionId}>
              <SelectTrigger>
                <SelectValue placeholder={t('memory.grantSessionPlaceholder')} />
              </SelectTrigger>
              <SelectContent>
                {sessionOptions.map((session) => (
                  <SelectItem key={session.id} value={session.id}>
                    {session.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t('memory.grantPermission')}>
              <Select value={permission} onValueChange={setPermission}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="read">{t('memory.permission.read')}</SelectItem>
                  <SelectItem value="write">{t('memory.permission.write')}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label={t('memory.grantMode')}>
              <Select value={mode} onValueChange={setMode}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="once">{t('memory.mode.once')}</SelectItem>
                  <SelectItem value="timed">{t('memory.mode.timed')}</SelectItem>
                  <SelectItem value="persistent">{t('memory.mode.persistent')}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          {mode === 'timed' ? (
            <Field label={t('memory.grantTtl')}>
              <Input
                type="number"
                min={1}
                value={ttlSeconds}
                onChange={(e) => setTtlSeconds(e.target.value)}
              />
            </Field>
          ) : null}
        </DialogBody>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            {t('memory.dialog.cancel')}
          </Button>
          <Button
            onClick={() =>
              onConfirm(
                spaceId,
                sessionId,
                permission,
                mode,
                mode === 'timed' ? Number.parseInt(ttlSeconds, 10) : undefined,
              )
            }
            disabled={!spaceId || !sessionId || (mode === 'timed' && !(Number.parseInt(ttlSeconds, 10) > 0))}
          >
            {t('memory.dialog.confirm')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function AuditTab() {
  const t = useT()
  const audit = useMemoryAudit()
  const rows = (audit.data ?? []) as Array<Record<string, unknown>>
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs text-fg-subtle">{t('memory.auditCount', { count: rows.length })}</p>
      {rows.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-fg-subtle">
          {t('memory.noAudit')}
        </p>
      ) : (
        rows.slice(0, 50).map((row, index) => (
          <p key={index} className="truncate text-[10px] text-fg-subtle">
            {String(row.created_at ?? '')} · {String(row.session_id ?? row.space_id ?? '')} ·{' '}
            {String(row.action ?? '')} · {String(row.detail ?? row.note ?? '')}
          </p>
        ))
      )}
    </div>
  )
}

function FilesTab() {
  const t = useT()
  const files = useMemoryFiles()
  const scopes = useMemoryScopes()
  const [selectedScope, setSelectedScope] = useState<string | null>(null)
  const [content, setContent] = useState('')

  const scopeRows = files.data ?? []
  const scopeList = scopes.data ?? []

  const read = async (scope: string) => {
    const result = await api.readMemoryFile(scope)
    setSelectedScope(scope)
    setContent(result.content)
  }

  return (
    <div className="flex min-h-[420px] gap-3">
      <section className="flex w-1/3 shrink-0 flex-col gap-1.5 overflow-y-auto">
        <p className="text-xs font-semibold text-fg">{t('memory.scopes')}</p>
        {scopeList.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('memory.noScopes')}</p>
        ) : (
          scopeList.map((scope) => (
            <button
              key={String(scope.scope)}
              type="button"
              onClick={() => void read(String(scope.scope))}
              className={cn(
                'rounded-lg border px-2.5 py-1.5 text-left transition-colors',
                selectedScope === String(scope.scope)
                  ? 'border-[var(--accent-border)] bg-accent-dim'
                  : 'border-border bg-surface-1 hover:border-border-strong',
              )}
            >
              <span className="block truncate font-mono text-[10px] text-fg">
                {String(scope.scope)}
              </span>
            </button>
          ))
        )}
        {scopeRows.length > 0 ? (
          <>
            <p className="mt-2 text-xs font-semibold text-fg">{t('memory.files')}</p>
            {scopeRows.map((file) => (
              <button
                key={String(file.scope)}
                type="button"
                onClick={() => void read(String(file.scope))}
                className="rounded-lg border border-border bg-surface-1 px-2.5 py-1.5 text-left hover:border-border-strong"
              >
                <span className="block truncate font-mono text-[10px] text-fg">
                  {String(file.scope)}/{String(file.name ?? 'MEMORY.md')}
                </span>
              </button>
            ))}
          </>
        ) : null}
      </section>

      <section className="panel flex min-w-0 flex-1 flex-col gap-2 p-4">
        {selectedScope ? (
          <>
            <p className="font-mono text-[10px] text-fg-subtle">{selectedScope}</p>
            <Textarea
              rows={14}
              value={content}
              onChange={(event) => setContent(event.target.value)}
            />
            <div className="flex items-center gap-2">
              <Button size="sm" onClick={() => void api.writeMemoryFile(selectedScope, content)}>
                {t('memory.saveFile')}
              </Button>
              <Button
                size="sm"
                variant="danger-ghost"
                onClick={() => {
                  if (selectedScope) {
                    api.deleteMemoryFile(selectedScope).then(() => {
                      setSelectedScope(null)
                      setContent('')
                    })
                  }
                }}
              >
                <Trash2 size={13} />
              </Button>
            </div>
          </>
        ) : (
          <p className="text-xs text-fg-subtle">{t('memory.selectScope')}</p>
        )}
      </section>
    </div>
  )
}

function SettingsTab() {
  const t = useT()
  const queryClient = useQueryClient()
  const settings = useMemorySettings()
  const archives = useMemoryArchives()
  const importTargets = useMemoryArchiveImportTargets()
  const values = (settings.data ?? {}) as Record<string, unknown>
  const [draftAutoRecord, setDraftAutoRecord] = useState<boolean | null>(null)
  const autoRecord = draftAutoRecord ?? Boolean(values.auto_record ?? true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [importTarget, setImportTarget] = useState('')
  const [importArchive, setImportArchive] = useState<string | null>(null)
  const [purgeArchive, setPurgeArchive] = useState<string | null>(null)

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.updateMemorySettings({ auto_record: autoRecord })
      setDraftAutoRecord(null)
      await queryClient.invalidateQueries({ queryKey: qk.memorySettings })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const doImport = async () => {
    if (!importArchive || !importTarget) return
    setBusy(true)
    setError(null)
    try {
      await api.importMemoryArchive(importArchive, importTarget)
      setImportArchive(null)
      setImportTarget('')
      await queryClient.invalidateQueries({ queryKey: qk.memoryArchives })
      await queryClient.invalidateQueries({ queryKey: qk.memoryArchiveImportTargets })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const doPurge = async () => {
    if (!purgeArchive) return
    setBusy(true)
    setError(null)
    try {
      await api.purgeMemoryArchive(purgeArchive)
      setPurgeArchive(null)
      await queryClient.invalidateQueries({ queryKey: qk.memoryArchives })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const archiveRows = (archives.data ?? []) as Array<Record<string, unknown>>
  const targetRows = (importTargets.data ?? []) as Array<Record<string, unknown>>

  return (
    <div className="flex flex-col gap-4 overflow-y-auto">
      <section className="flex flex-col gap-2">
        <p className="text-xs font-semibold text-fg">{t('memory.settingsTitle')}</p>
        {error ? <p className="text-[11px] text-danger">{error}</p> : null}
        <div className="flex items-center justify-between gap-2 rounded-lg border border-border bg-surface-1 px-3 py-2">
          <div>
            <p className="text-xs text-fg">{t('memory.autoRecord')}</p>
            <p className="text-[10px] text-fg-subtle">{t('memory.autoRecordHint')}</p>
          </div>
          <Switch checked={autoRecord} onCheckedChange={setDraftAutoRecord} />
        </div>
        <div className="flex justify-end">
          <Button size="sm" disabled={busy || draftAutoRecord === null} onClick={() => void save()}>
            {busy ? t('memory.dialog.saving') : t('memory.dialog.save')}
          </Button>
        </div>
        {Object.entries(values)
          .filter(([key]) => key !== 'auto_record')
          .map(([key, value]) => (
            <div key={key} className="flex items-start gap-2 text-[11px]">
              <span className="w-44 shrink-0 text-fg-subtle">{key}</span>
              <span className="min-w-0 break-all text-fg">{String(value)}</span>
            </div>
          ))}
      </section>

      <section className="flex flex-col gap-2">
        <p className="text-xs font-semibold text-fg">{t('memory.archivesTitle')}</p>
        {archiveRows.length === 0 ? (
          <p className="text-[11px] text-fg-subtle">{t('memory.noArchives')}</p>
        ) : (
          archiveRows.map((archive) => {
            const sid = String(archive.session_id ?? '')
            return (
              <div key={sid} className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-surface-1 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <p className="truncate font-mono text-[11px] text-fg">{sid}</p>
                  <p className="text-[10px] text-fg-subtle">{String(archive.completed_at ?? '')}</p>
                </div>
                <Button size="sm" variant="secondary" onClick={() => setImportArchive(sid)}>
                  {t('memory.archiveImport')}
                </Button>
                <Button size="sm" variant="danger-ghost" onClick={() => setPurgeArchive(sid)}>
                  {t('memory.archivePurge')}
                </Button>
              </div>
            )
          })
        )}
      </section>

      <Dialog open={importArchive !== null} onOpenChange={(value) => { if (!value) { setImportArchive(null); setImportTarget('') } }}>
        <DialogContent className="w-[min(440px,calc(100vw-32px))]">
          <DialogHeader>
            <DialogTitle>{t('memory.archiveImportTitle')}</DialogTitle>
            <DialogDescription>{t('memory.archiveImportDesc')}</DialogDescription>
          </DialogHeader>
          <DialogBody>
            <Field label={t('memory.archiveImportTarget')}>
              <Select value={importTarget || undefined} onValueChange={setImportTarget}>
                <SelectTrigger>
                  <SelectValue placeholder={t('memory.archiveImportPlaceholder')} />
                </SelectTrigger>
                <SelectContent>
                  {targetRows.map((target) => (
                    <SelectItem key={String(target.scope)} value={String(target.scope)}>
                      {String(target.label ?? target.scope)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setImportArchive(null)}>{t('memory.dialog.cancel')}</Button>
            <Button disabled={!importTarget || busy} onClick={() => void doImport()}>
              {t('memory.archiveImport')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={purgeArchive !== null}
        title={t('memory.archivePurgeTitle')}
        description={t('memory.archivePurgeDesc')}
        confirmLabel={t('memory.archivePurge')}
        busy={busy}
        onConfirm={() => void doPurge()}
        onOpenChange={(open) => { if (!open) setPurgeArchive(null) }}
      />
    </div>
  )
}
