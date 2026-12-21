import { ArrowDown, Bot, User } from 'lucide-react'
import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import type { GroupMember, GroupMessage } from '../../api/types'
import { useT } from '../../lib/i18n'
import { cn, formatTime } from '../../lib/utils'
import { Button } from '../../components/ui/button'
import { EmptyState } from '../../components/ui/empty-state'
import { LoadingBlock } from '../../components/ui/spinner'
import { MarkdownMessage } from '../workbench/MarkdownMessage'
import { dividerTone, intentAskOf, isDivider, messageAuthor } from './group-utils'

export interface GroupLiveSpeaker {
  memberId: string
  name: string
  text: string
  tools: number
}

type Row =
  | { key: string; kind: 'message'; message: GroupMessage }
  | { key: string; kind: 'divider'; message: GroupMessage }
  | { key: string; kind: 'live'; live: GroupLiveSpeaker }

export function GroupTimeline({
  messages,
  members,
  live,
  isLoading,
}: {
  messages: GroupMessage[]
  members: GroupMember[]
  live?: GroupLiveSpeaker | null
  isLoading: boolean
}) {
  const t = useT()
  const scrollRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)
  const [atBottom, setAtBottom] = useState(true)
  const [hasNew, setHasNew] = useState(false)

  const rows = useMemo<Row[]>(() => {
    const next: Row[] = messages.map((message) =>
      isDivider(message)
        ? { key: `divider-${message.id}`, kind: 'divider', message }
        : { key: `message-${message.id}`, kind: 'message', message },
    )
    if (live && live.text.trim()) {
      next.push({ key: `live-${live.memberId}`, kind: 'live', live })
    }
    return next
  }, [messages, live])

  const prevCountRef = useRef(rows.length)
  // TanStack Virtual intentionally exposes non-memoizable functions.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) => (rows[index]?.kind === 'divider' ? 44 : 104),
    overscan: 6,
    getItemKey: (index) => rows[index]?.key ?? index,
    paddingStart: 16,
    paddingEnd: 20,
  })

  const jumpToLatest = (smooth = false) => {
    const element = scrollRef.current
    if (!element) return
    atBottomRef.current = true
    setAtBottom(true)
    setHasNew(false)
    element.scrollTo({ top: element.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
  }

  const handleScroll = () => {
    const element = scrollRef.current
    if (!element) return
    const stick = element.scrollHeight - element.scrollTop - element.clientHeight <= 80
    if (stick !== atBottomRef.current) {
      atBottomRef.current = stick
      setAtBottom(stick)
      if (stick) setHasNew(false)
    }
  }

  useLayoutEffect(() => {
    const grew = rows.length > prevCountRef.current
    prevCountRef.current = rows.length
    if (!grew) return
    if (atBottomRef.current) {
      requestAnimationFrame(() => {
        const element = scrollRef.current
        if (element && atBottomRef.current) element.scrollTop = element.scrollHeight
      })
    } else if (rows.length > 1) {
      setHasNew(true)
    }
    // The row count is the only signal that matters for tail following.
  }, [rows.length])

  if (isLoading && rows.length === 0) {
    return <LoadingBlock label={t('common.loading')} className="h-full" />
  }

  if (rows.length === 0) {
    return (
      <div className="flex h-full items-center justify-center px-6">
        <EmptyState
          icon={<Bot />}
          title={t('group.timeline.empty')}
          hint={t('group.timeline.emptyHint')}
        />
      </div>
    )
  }

  return (
    <div className="relative flex h-full min-h-0 flex-col">
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        role="log"
        aria-label={t('group.page.title')}
        className="min-h-0 flex-1 overflow-y-auto"
      >
        <div style={{ height: virtualizer.getTotalSize(), position: 'relative', width: '100%' }}>
          {virtualizer.getVirtualItems().map((item) => {
            const row = rows[item.index]
            if (!row) return null
            return (
              <div
                key={item.key}
                data-index={item.index}
                ref={virtualizer.measureElement}
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  width: '100%',
                  transform: `translateY(${item.start}px)`,
                }}
                className="px-4 pb-3 pt-1"
              >
                {row.kind === 'divider' ? (
                  <GroupDivider message={row.message} />
                ) : row.kind === 'live' ? (
                  <LiveBubble live={row.live} />
                ) : (
                  <MessageBubble message={row.message} members={members} />
                )}
              </div>
            )
          })}
        </div>
      </div>
      {!atBottom ? (
        <div className="pointer-events-none absolute inset-x-0 bottom-3 flex justify-center">
          <Button
            size="sm"
            variant="secondary"
            className="pointer-events-auto shadow-[var(--shadow-1)]"
            onClick={() => jumpToLatest(true)}
          >
            <ArrowDown /> {hasNew ? t('chat.newMessages') : t('chat.backToLatest')}
          </Button>
        </div>
      ) : null}
    </div>
  )
}

function GroupDivider({ message }: { message: GroupMessage }) {
  const tone = dividerTone(message)
  return (
    <div
      data-group-divider={message.kind}
      className="flex items-center gap-3 py-1.5"
      role="separator"
      aria-label={message.content}
    >
      <span
        className={cn(
          'h-px flex-1',
          tone === 'success'
            ? 'bg-success/35'
            : tone === 'danger'
              ? 'bg-danger/35'
              : tone === 'warning'
                ? 'bg-warning/35'
                : 'bg-border',
        )}
      />
      <span
        className={cn(
          'rounded-full border px-2.5 py-0.5 text-[10px] font-medium tracking-wide',
          tone === 'success'
            ? 'border-success/35 bg-success-dim text-success'
            : tone === 'danger'
              ? 'border-danger/35 bg-danger-dim text-danger'
              : tone === 'warning'
                ? 'border-warning/35 bg-warning-dim text-warning'
                : 'border-border bg-surface-2 text-fg-subtle',
        )}
      >
        {message.content}
      </span>
      <span
        className={cn(
          'h-px flex-1',
          tone === 'success'
            ? 'bg-success/35'
            : tone === 'danger'
              ? 'bg-danger/35'
              : tone === 'warning'
                ? 'bg-warning/35'
                : 'bg-border',
        )}
      />
    </div>
  )
}

function MessageBubble({ message, members }: { message: GroupMessage; members: GroupMember[] }) {
  const t = useT()
  const isUser = message.role === 'user'
  const author = messageAuthor(message, members, t('group.timeline.you'))
  const time = message.created_at ? formatTime(message.created_at, true) : ''
  const ask = intentAskOf(message)

  return (
    <div className={cn('flex', isUser ? 'justify-end' : 'justify-start')}>
      <article
        data-group-message-id={message.id}
        data-sender-role={message.role}
        className={cn(
          'min-w-0 max-w-[min(780px,100%)] rounded-xl border px-3.5 py-2.5',
          isUser ? 'border-border bg-surface-2' : 'border-border bg-surface-1/60',
        )}
      >
        <div className="mb-1.5 flex items-center gap-1.5">
          {isUser ? (
            <User size={13} className="shrink-0 text-fg-muted" />
          ) : (
            <Bot size={13} className="shrink-0 text-fg-muted" />
          )}
          <span className="max-w-[220px] truncate text-[11px] font-semibold text-fg-muted">
            {author}
          </span>
          {message.status && message.status !== 'completed' && message.status !== 'created' ? (
            <span className="text-[10px] text-fg-subtle">{message.status}</span>
          ) : null}
          <span className="ml-auto shrink-0 text-[10px] tabular-nums text-fg-subtle">{time}</span>
        </div>
        {ask && (ask.ask || ask.expected_action || ask.done_criteria || ask.intent_ref) ? (
          <div
            data-intent-ask="true"
            className="mb-2 rounded-md border border-[var(--accent-border)] bg-surface-2/70 px-2.5 py-1.5 text-[10px] leading-relaxed text-fg-muted"
          >
            <div className="mb-0.5 flex flex-wrap items-center gap-1.5 font-medium text-fg-subtle">
              <span>{t('group.intent.ask.title')}</span>
              {ask.round_no ? <span>R{ask.round_no}</span> : null}
              {ask.intent_ref ? <span className="font-mono">{ask.intent_ref}</span> : null}
            </div>
            {ask.ask ? (
              <p>
                {t('group.intent.ask.task')}：{ask.ask}
              </p>
            ) : null}
            {ask.expected_action ? (
              <p>
                {t('group.intent.ask.expected')}：{ask.expected_action}
              </p>
            ) : null}
            {ask.done_criteria ? (
              <p>
                {t('group.intent.ask.done')}：{ask.done_criteria}
              </p>
            ) : null}
          </div>
        ) : null}
        {message.content.trim() ? <MarkdownMessage text={message.content} /> : null}
      </article>
    </div>
  )
}

function LiveBubble({ live }: { live: GroupLiveSpeaker }) {
  const t = useT()
  return (
    <div className="flex justify-start">
      <div
        data-live="true"
        className="min-w-0 max-w-[min(780px,100%)] rounded-xl border border-[var(--accent-border)] bg-surface-1 px-3.5 py-2.5 shadow-[0_0_0_1px_var(--accent-border)]"
      >
        <div className="mb-1.5 flex items-center gap-1.5">
          <Bot size={13} className="shrink-0 text-accent" />
          <span className="max-w-[220px] truncate text-[11px] font-semibold text-fg-muted">
            {live.name}
          </span>
          <span className="flex items-center gap-1 text-[10px] text-accent">
            <span className="size-1.5 animate-pulse rounded-full bg-accent" />
            {t('group.timeline.live')}
          </span>
          {live.tools > 0 ? (
            <span className="text-[10px] text-fg-subtle">
              {t('chat.toolCalls')} {live.tools}
            </span>
          ) : null}
        </div>
        <MarkdownMessage text={live.text} />
      </div>
    </div>
  )
}
