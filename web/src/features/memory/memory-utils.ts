import type { MemorySpace } from '../../api/types'

export function isMemorySpaceArchived(
  space: Pick<MemorySpace, 'status'> & { archived_at?: string | null } | null | undefined,
): boolean {
  return Boolean(space && (space.status === 'archived' || space.archived_at))
}
