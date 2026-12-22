import {
  BrainCircuit,
  Eye,
  LayoutDashboard,
  ListChecks,
  Network,
  Settings,
  ShieldCheck,
  UsersRound,
} from 'lucide-react'
import type { ComponentType } from 'react'
import { NavLink } from 'react-router-dom'
import { useT } from '../../lib/i18n'
import { cn } from '../../lib/utils'

interface NavItem {
  to: string
  labelKey: string
  icon: ComponentType<{ size?: number | string; className?: string }>
}

const items: NavItem[] = [
  { to: '/console', labelKey: 'nav.workbench', icon: LayoutDashboard },
  { to: '/groups', labelKey: 'nav.groups', icon: UsersRound },
  { to: '/topology', labelKey: 'nav.topology', icon: Network },
  { to: '/tasks', labelKey: 'nav.tasks', icon: ListChecks },
  { to: '/supervision', labelKey: 'nav.supervision', icon: Eye },
  { to: '/memory', labelKey: 'nav.memory', icon: BrainCircuit },
  { to: '/permissions', labelKey: 'nav.permissions', icon: ShieldCheck },
]

export function NavItems() {
  const t = useT()
  return (
    <nav className="flex shrink-0 flex-col gap-0.5 px-2 py-2" aria-label="Primary">
      {items.map((item) => (
        <NavLink
          key={item.to}
          to={item.to}
          className={({ isActive }) =>
            cn(
              'group flex h-8 items-center gap-2.5 rounded-lg px-2.5 text-[var(--font-size-sm)] font-medium transition-colors',
              'text-fg-muted hover:bg-surface-2 hover:text-fg',
              isActive && 'bg-surface-3 text-fg',
            )
          }
        >
          {({ isActive }) => (
            <>
              <item.icon size={15} className={isActive ? 'text-accent' : 'text-fg-subtle'} />
              <span className="flex-1 truncate">{t(item.labelKey)}</span>
              {isActive ? <span className="h-3.5 w-0.5 rounded-full bg-accent" /> : null}
            </>
          )}
        </NavLink>
      ))}
      <div className="my-1 h-px bg-border" />
      <NavLink
        to="/settings"
        className={({ isActive }) =>
          cn(
            'flex h-8 items-center gap-2.5 rounded-lg px-2.5 text-[var(--font-size-sm)] font-medium transition-colors',
            'text-fg-muted hover:bg-surface-2 hover:text-fg',
            isActive && 'bg-surface-3 text-fg',
          )
        }
      >
        {({ isActive }) => (
          <>
            <Settings size={15} className={isActive ? 'text-accent' : 'text-fg-subtle'} />
            <span className="flex-1 truncate">{t('nav.settings')}</span>
          </>
        )}
      </NavLink>
    </nav>
  )
}
