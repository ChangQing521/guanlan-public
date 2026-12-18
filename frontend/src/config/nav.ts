import { BookOpen, CalendarDays, Database, Home, LineChart, Settings2 } from 'lucide-react'
import type { Page } from '../types/ui'

export const TIMEFRAMES = ['1m', '5m', '15m', '1h', '4h', '1d'] as const

export const DRAWING_FUTURE_BARS = 96
export const DRAWING_VISIBLE_FUTURE_BARS = 8
export const LEGACY_POSITION_WIDTH_PX = 200
export const TRADE_PANEL_MIN_WIDTH = 350
export const TRADE_PANEL_MAX_WIDTH = 560
export const getDefaultTradePanelWidth = () => Math.min(480, Math.max(TRADE_PANEL_MIN_WIDTH, Math.round(window.innerWidth * 0.26)))
export const clampTradePanelWidth = (value: number) => Math.min(TRADE_PANEL_MAX_WIDTH, Math.max(TRADE_PANEL_MIN_WIDTH, Math.round(value)))

export const navItems: { page: Page; label: string; icon: typeof Home }[] = [
  { page: 'lobby', label: '训练大厅', icon: Home },
  { page: 'workbench', label: '训练工作台', icon: LineChart },
  { page: 'calendar', label: '训练日历', icon: CalendarDays },
  { page: 'review', label: '训练数据中心', icon: BookOpen },
  { page: 'market', label: '行情数据管理', icon: Database },
  { page: 'settings', label: '设置中心', icon: Settings2 },
]
