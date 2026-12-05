import { create } from 'zustand'

export type DockTab = 'inspector' | 'canvas'

interface CanvasState {
  /** 每个会话独立的右侧容器状态（规格 §11：旧 inspectorVisible 不控制所有会话的画布）。 */
  tabBySession: Record<string, DockTab>
  canvasWidthBySession: Record<string, number>
  activeCanvasBySession: Record<string, string | null>
  collapsedIds: Record<string, string[]>
  highlightedIds: Record<string, string[]>
  selectedNodeId: string | null
  openIntentByCanvas: Record<string, boolean>
  /** 缺陷 6：canvas.opened 可强制显示右侧容器（inspectorVisible=false 时）。 */
  canvasForcedBySession: Record<string, boolean>
  setTab: (sessionId: string, tab: DockTab) => void
  setCanvasWidth: (sessionId: string, width: number) => void
  setActiveCanvas: (sessionId: string, canvasId: string | null) => void
  setCollapsed: (canvasId: string, ids: string[]) => void
  setHighlighted: (canvasId: string, ids: string[]) => void
  setSelectedNode: (nodeId: string | null) => void
  markOpened: (canvasId: string, openIntent: boolean) => void
  clearOpened: (canvasId: string) => void
}

export const DEFAULT_WIDTH = 480

export const useCanvasStore = create<CanvasState>((set) => ({
  tabBySession: {},
  canvasWidthBySession: {},
  activeCanvasBySession: {},
  collapsedIds: {},
  highlightedIds: {},
  selectedNodeId: null,
  openIntentByCanvas: {},
  canvasForcedBySession: {},
  setTab: (sessionId, tab) =>
    set((state) => ({ tabBySession: { ...state.tabBySession, [sessionId]: tab } })),
  setCanvasWidth: (sessionId, width) =>
    set((state) => ({
      canvasWidthBySession: {
          ...state.canvasWidthBySession,
          [sessionId]: Math.max(360, Math.min(960, Math.round(width))),
        },
      })),
  setActiveCanvas: (sessionId, canvasId) =>
    set((state) => ({
      activeCanvasBySession: { ...state.activeCanvasBySession, [sessionId]: canvasId },
    })),
  setCollapsed: (canvasId, ids) =>
    set((state) => ({ collapsedIds: { ...state.collapsedIds, [canvasId]: ids } })),
  setHighlighted: (canvasId, ids) =>
    set((state) => ({ highlightedIds: { ...state.highlightedIds, [canvasId]: ids } })),
  setSelectedNode: (nodeId) => set({ selectedNodeId: nodeId }),
  markOpened: (canvasId, openIntent) =>
    set((state) => ({ openIntentByCanvas: { ...state.openIntentByCanvas, [canvasId]: openIntent } })),
  clearOpened: (canvasId) =>
    set((state) => {
      const next = { ...state.openIntentByCanvas }
      delete next[canvasId]
      return { openIntentByCanvas: next }
    }),
}))

export function canvasWidth(sessionId: string): number {
  const v = useCanvasStore.getState().canvasWidthBySession[sessionId]
  return v ?? DEFAULT_WIDTH
}