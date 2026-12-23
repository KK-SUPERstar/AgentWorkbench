import { Send, Zap } from 'lucide-react'
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/endpoints'
import { qk } from '../../api/queries'
import type { Group, GroupMember } from '../../api/types'
import { useT } from '../../lib/i18n'
import { cn } from '../../lib/utils'
import { useAppStore } from '../../stores/app'
import { Button } from '../../components/ui/button'
import { Textarea } from '../../components/ui/input'
import { dispatchableMembers, userMember } from './group-utils'

type SendMode = 'safe' | 'interrupt'

export function GroupComposer({
  group,
  running,
}: {
  group: Group
  running: boolean
}) {
  const t = useT()
  const queryClient = useQueryClient()
  const pushToast = useAppStore((state) => state.pushToast)
  const [text, setText] = useState('')
  const [mentions, setMentions] = useState<string[]>([])
  const [mode, setMode] = useState<SendMode>('safe')
  const [sending, setSending] = useState(false)

  const sender = userMember(group)?.session_id ?? `user:${group.id}`
  const speakers: GroupMember[] = dispatchableMembers(group)
  const active = group.status === 'active'

  const toggleMention = (sessionId: string) => {
    setMentions((prev) =>
      prev.includes(sessionId) ? prev.filter((item) => item !== sessionId) : [...prev, sessionId],
    )
  }

  const send = async () => {
    const content = text.trim()
    if (!content || sending || !sender || !active) return
    setSending(true)
    try {
      const result = (await api.sendGroupMessage(group.id, {
        sender_session_id: sender,
        text: content,
        mention_session_ids: mentions,
        mode,
      })) as { status?: string; error?: string; interrupted?: boolean }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: qk.messages(`group:${group.id}`) }),
        queryClient.invalidateQueries({ queryKey: qk.group(group.id) }),
        queryClient.invalidateQueries({ queryKey: qk.groupProgress(group.id) }),
        queryClient.invalidateQueries({ queryKey: qk.groups }),
      ])
      if (result.status === 'queued_interjection') {
        pushToast({ kind: 'info', title: t('group.toast.queued') })
      } else if (result.status === 'duplicate') {
        pushToast({ kind: 'info', title: t('group.toast.duplicate') })
      } else if (result.status === 'denied' || result.status === 'error') {
        pushToast({
          kind: 'error',
          title: t('group.error.send'),
          detail: result.error ?? result.status,
        })
        return
      } else if (result.interrupted) {
        pushToast({ kind: 'info', title: t('group.toast.interrupted') })
      } else {
        pushToast({ kind: 'success', title: t('toast.sent') })
      }
      setText('')
      setMentions([])
      setMode('safe')
    } catch (error) {
      pushToast({
        kind: 'error',
        title: t('group.error.send'),
        detail: error instanceof Error ? error.message : String(error),
      })
    } finally {
      setSending(false)
    }
  }

  const disabled = !active || !sender || sending
  const placeholder = !active
    ? `${t('group.composer.disabled')} — ${t('group.composer.disabledHint')}`
    : !sender
      ? t('group.composer.noUser')
      : t('group.composer.placeholder')

  return (
    <div className="shrink-0 border-t border-border bg-[var(--canvas)] px-4 py-3">
      <div className="mx-auto max-w-[880px]">
        {active && speakers.length > 0 ? (
          <div className="mb-2 flex flex-wrap items-center gap-1.5">
            <span className="text-[10px] font-medium text-fg-subtle">{t('group.composer.mentions')}</span>
            {speakers.map((member) => {
              const checked = mentions.includes(member.session_id)
              return (
                <button
                  key={member.session_id}
                  type="button"
                  aria-pressed={checked}
                  onClick={() => toggleMention(member.session_id)}
                  className={cn(
                    'rounded-full border px-2 py-0.5 text-[10px] transition-colors',
                    checked
                      ? 'border-[var(--accent-border)] bg-accent-dim text-accent'
                      : 'border-border bg-surface-2 text-fg-muted hover:border-border-strong hover:text-fg',
                  )}
                >
                  @{member.name ?? member.session_id}
                </button>
              )
            })}
            <span className="text-[10px] text-fg-subtle">{t('group.composer.mentionHint')}</span>
          </div>
        ) : null}

        <div className="rounded-xl border border-border bg-surface-1 p-2 shadow-[var(--shadow-1)] focus-within:border-[var(--border-focus)]/60">
          <Textarea
            value={text}
            rows={2}
            placeholder={placeholder}
            aria-label={t('group.composer.placeholder')}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                void send()
              }
            }}
            className="resize-none overflow-y-auto border-0 bg-transparent px-1.5 py-1 text-[var(--font-size-base)] leading-relaxed focus:ring-0"
            disabled={disabled}
          />
          <div className="flex items-center justify-between gap-2 px-1 pb-0.5 pt-1">
            <div className="flex min-w-0 items-center gap-2">
              {running ? (
                <>
                  <div
                    className="flex items-center rounded-md border border-border bg-surface-2 p-0.5"
                    role="group"
                    aria-label={t('group.composer.mode.safe')}
                  >
                    <button
                      type="button"
                      aria-pressed={mode === 'safe'}
                      onClick={() => setMode('safe')}
                      className={cn(
                        'rounded px-1.5 py-0.5 text-[10px] font-medium transition-colors',
                        mode === 'safe' ? 'bg-accent text-accent-ink' : 'text-fg-muted hover:text-fg',
                      )}
                    >
                      {t('group.composer.mode.safe')}
                    </button>
                    <button
                      type="button"
                      aria-pressed={mode === 'interrupt'}
                      onClick={() => setMode('interrupt')}
                      className={cn(
                        'flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium transition-colors',
                        mode === 'interrupt'
                          ? 'bg-danger text-[#1a0500]'
                          : 'text-fg-muted hover:text-fg',
                      )}
                    >
                      <Zap size={9} /> {t('group.composer.mode.interrupt')}
                    </button>
                  </div>
                  <span className="hidden min-w-0 truncate text-[10px] text-fg-subtle sm:block">
                    {mode === 'safe'
                      ? t('group.composer.mode.safeHint')
                      : t('group.composer.mode.interruptHint')}
                  </span>
                </>
              ) : (
                <span className="min-w-0 truncate text-[10px] text-fg-subtle">
                  {active
                    ? t('group.composer.mentionHint')
                    : t('group.composer.disabledHint')}
                </span>
              )}
            </div>
            <Button size="sm" onClick={() => void send()} disabled={disabled || !text.trim()}>
              <Send /> {t('group.composer.send')}
            </Button>
          </div>
        </div>
        {running ? (
          <div className="mt-1.5 px-1 text-[10px] text-fg-subtle">{t('group.composer.running')}</div>
        ) : null}
      </div>
    </div>
  )
}
