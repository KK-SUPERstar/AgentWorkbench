import { useEffect } from 'react'
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useSessions } from '../../api/queries'
import { useAppStore } from '../../stores/app'
import {
  MemoryPage,
  SettingsPage,
  SupervisionPage,
  TasksPage,
  TopologyPage,
} from '../../features/scaffold/PlaceholderPages'
import { GroupsPage } from '../../features/groups/GroupsPage'
import { PermissionsPage } from '../../features/permissions/PermissionsPage'
import { WorkbenchPage } from '../../features/workbench/WorkbenchPage'
import { ConsolePage } from '../../features/console/ConsolePage'
import { TaskDetailPage } from '../../features/tasks/TaskDetailPage'
import { Sidebar } from './Sidebar'
import { TopBar } from './TopBar'
import { TabBar } from './TabBar'
import { StatusBar } from './StatusBar'
import { GlobalDialogs } from './GlobalDialogs'
import { ToastViewport } from '../../components/ui/toast'

export function AppShell() {
  const location = useLocation()
  const navigate = useNavigate()
  const sessionsQuery = useSessions(false)
  const sessions = useAppStore((state) => state.sessions)
  const selectedId = useAppStore((state) => state.selectedSessionId)
  const setSessions = useAppStore((state) => state.setSessions)
  const pruneTabs = useAppStore((state) => state.pruneTabs)
  const selectSession = useAppStore((state) => state.selectSession)
  const openDialog = useAppStore((state) => state.openDialog)
  const workbench = location.pathname.startsWith('/workbench')

  useEffect(() => {
    if (!sessionsQuery.data) return
    setSessions(sessionsQuery.data)
    pruneTabs(new Set(sessionsQuery.data.map((session) => session.id)))
  }, [sessionsQuery.data, setSessions, pruneTabs])

  useEffect(() => {
    if (!sessions.length) return
    if (selectedId && sessions.some((session) => session.id === selectedId)) return
    const first = sessions[0]
    if (!first) return
    selectSession(first.id)
    if (location.pathname === '/workbench') {
      navigate(`/workbench/${first.id}`, { replace: true })
    }
  }, [sessions, selectedId, selectSession, navigate, location.pathname])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        openDialog('command-palette')
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [openDialog])

  return (
    <div className="flex h-full w-full overflow-hidden bg-canvas text-fg">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar />
        {workbench ? <TabBar /> : null}
        <main className={workbench ? 'dot-grid relative min-h-0 flex-1 overflow-hidden' : 'relative min-h-0 flex-1 overflow-hidden'}>
          <Routes>
            <Route path="/" element={<Navigate to="/console" replace />} />
            <Route path="/console" element={<ConsolePage />} />
            <Route path="/workbench" element={<Navigate to="/console" replace />} />
            <Route path="/workbench/:sessionId" element={<WorkbenchPage />} />
            <Route path="/groups" element={<GroupsPage />} />
            <Route path="/groups/:groupId" element={<GroupsPage />} />
            <Route path="/topology" element={<TopologyPage />} />
            <Route path="/tasks" element={<TasksPage />} />
            <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
            <Route path="/supervision" element={<SupervisionPage />} />
            <Route path="/permissions" element={<PermissionsPage />} />
            <Route path="/memory" element={<MemoryPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="*" element={<Navigate to="/console" replace />} />
          </Routes>
        </main>
        <StatusBar />
      </div>
      <GlobalDialogs />
      <ToastViewport />
    </div>
  )
}
