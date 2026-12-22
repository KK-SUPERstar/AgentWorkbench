import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { GroupMember } from '../../api/types'
import { GroupMemberStatusRail } from './GroupMemberStatusRail'

const members: GroupMember[] = [
  { session_id: 'a', role: 'speaker', speak_order: 0, name: 'Alpha', status: 'running' },
  { session_id: 'b', role: 'speaker', speak_order: 1, name: 'Beta', status: 'idle' },
  { session_id: 'c', role: 'speaker', speak_order: 2, name: 'Gamma', status: 'idle' },
]

describe('GroupMemberStatusRail', () => {
  it('renders speaking to waiting handoff and leaves other members online', () => {
    render(
      <GroupMemberStatusRail
        members={members}
        currentSpeakerId="a"
        nextSpeakerId="b"
        groupStatus="active"
      />,
    )

    expect(screen.getByTestId('group-member-status-speaking')).toHaveTextContent('Alpha')
    expect(screen.getByTestId('group-member-status-waiting')).toHaveTextContent('Beta')
    expect(screen.getByTestId('group-member-status-online')).toHaveTextContent('Gamma')
    expect(screen.getByTestId('group-member-handoff-arrow')).toBeInTheDocument()
  })

  it('shows a thinking badge and flags a downgraded member when model support is false', () => {
    const thinkingMembers: GroupMember[] = [
      {
        ...members[0],
        member_intent: { goal: 'g', done_criteria: 'd', thinking: 'high' },
        model_supports_thinking: true,
      },
      {
        ...members[1],
        member_intent: { goal: 'g', done_criteria: 'd', thinking: 'high' },
        model_supports_thinking: false,
      },
      members[2],
    ]
    render(
      <GroupMemberStatusRail
        members={thinkingMembers}
        currentSpeakerId="a"
        nextSpeakerId="b"
        groupStatus="active"
      />,
    )
    expect(screen.getByTestId('member-thinking-badge-a')).toBeInTheDocument()
    const downgraded = screen.getByTestId('member-thinking-badge-b')
    expect(downgraded).toHaveAttribute('title')
    expect(screen.queryByTestId('member-thinking-badge-c')).not.toBeInTheDocument()
  })
})
