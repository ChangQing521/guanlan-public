import { ChevronsLeft, ChevronsRight, Settings2 } from 'lucide-react'
import type { Page } from '../types/ui'
import { navItems } from '../config/nav'

function Sidebar({
  page,
  setPage,
  collapsed,
  onToggle,
  healthOk,
  healthLabel,
  activeTraining,
}: {
  page: Page
  setPage: (page: Page) => void
  collapsed: boolean
  onToggle: () => void
  healthOk: boolean
  healthLabel: string
  activeTraining: boolean
}) {
  return (
    <aside className="sidebar" aria-label="主导航">
      <div className="brand-lockup">
        <img className="brand-lockup-image" src="/assets/guanlan-lockup.png" alt="观澜" />
        <button className="sidebar-toggle" type="button" onClick={onToggle} title={collapsed ? '展开侧栏' : '折叠侧栏'} aria-label={collapsed ? '展开侧栏' : '折叠侧栏'}>
          {collapsed ? <ChevronsRight size={16} /> : <ChevronsLeft size={16} />}
        </button>
      </div>
      <nav className="primary-nav">
        {navItems.map((item) => {
          const Icon = item.icon
          const showDot = (item.page === 'workbench' && activeTraining) || (item.page === page && item.page !== 'workbench')
          return (
            <button
              key={item.page}
              className={`nav-item ${page === item.page ? 'active' : ''}`}
              onClick={() => setPage(item.page)}
              title={collapsed ? item.label : undefined}
              aria-current={page === item.page ? 'page' : undefined}
            >
              <Icon size={19} strokeWidth={1.7} />
              <span>{item.label}</span>
              {showDot && <i className="nav-dot" />}
            </button>
          )
        })}
      </nav>
      <div className="sidebar-footer">
        <div className={`health-pill ${healthOk ? '' : 'warn'}`} title="本地 API 状态">
          <i />
          <span className="sidebar-label">{healthLabel}</span>
        </div>
        <button className="nav-item" type="button" onClick={() => setPage('settings')} title="设置中心">
          <Settings2 size={18} strokeWidth={1.7} />
          <span>设置中心</span>
        </button>
      </div>
    </aside>
  )
}

export default Sidebar
