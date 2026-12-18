import { useEffect, useState } from 'react'
import { KeyRound, ShieldAlert } from 'lucide-react'
import { localTimeZone } from '../lib/format'
import { Panel } from '../components/ui'
import type { Settings } from '../types/ui'

function SettingsPage({ settings, updateSettings, clearTrainingArchive }: { settings: Settings; updateSettings: (settings: Settings) => void; clearTrainingArchive: () => void }) {
  const [draft, setDraft] = useState(settings)
  const [apiKey, setApiKey] = useState(() => localStorage.getItem('kline_api_key') || '')

  useEffect(() => {
    setDraft({ ...settings, timezone: localTimeZone, theme: 'dark', proxy_port: Number(settings.proxy_port || 7897) })
  }, [settings])

  const saveApiKey = () => {
    const value = apiKey.trim()
    if (value) localStorage.setItem('kline_api_key', value)
    else localStorage.removeItem('kline_api_key')
    window.location.reload()
  }

  return (
    <div className="page page-market">
      <div className="market-header">
        <div>
          <p className="eyebrow">LOCAL PREFERENCES</p>
          <h1>设置中心</h1>
          <p className="hero-copy">设置会保存到本机数据库；API Key 仅存在浏览器本地，用于连接受保护的训练 API。</p>
        </div>
      </div>

      <div className="health-grid" style={{ gridTemplateColumns: 'repeat(2, minmax(0, 1fr))' }}>
        <Panel title="训练默认值" className="health-card">
          <div className="settings-form">
            <label>
              时区
              <input value={`${localTimeZone}（与电脑同步）`} readOnly />
            </label>
            <label>
              默认初始资金
              <input
                value={draft.default_equity}
                onChange={(event) => setDraft({ ...draft, default_equity: event.target.value })}
                inputMode="decimal"
              />
            </label>
            <label>
              系统代理端口
              <input
                type="number"
                min={1}
                max={65535}
                value={draft.proxy_port}
                onChange={(event) => setDraft({ ...draft, proxy_port: Number(event.target.value) || 7897 })}
              />
              <small>行情同步默认使用 127.0.0.1:{draft.proxy_port || 7897}</small>
            </label>
            <button className="primary-btn compact" type="button" onClick={() => updateSettings({ ...draft, timezone: localTimeZone, theme: 'dark' })}>
              保存设置
            </button>
          </div>
        </Panel>

        <Panel title="API 访问" className="health-card">
          <div className="settings-form">
            <label>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <KeyRound size={14} /> API Key（可选）
              </span>
              <input
                type="password"
                value={apiKey}
                onChange={(event) => setApiKey(event.target.value)}
                placeholder="服务端设置了 KLINE_API_KEY 时填写"
              />
              <small>仅保存在本机浏览器；服务端开启鉴权后，所有请求会带上 X-API-Key。</small>
            </label>
            <button className="primary-btn compact" type="button" onClick={saveApiKey}>
              保存 API Key
            </button>
          </div>
        </Panel>
      </div>

      <div className="settings-danger">
        <h3>
          <ShieldAlert size={16} style={{ verticalAlign: -2, marginRight: 6 }} />
          危险操作
        </h3>
        <p style={{ color: 'var(--muted)', fontSize: 13, marginBottom: 12 }}>
          删除训练记录或恢复备份会覆盖本机数据，请确认后再执行。行情数据不会被删除。
        </p>
        <button
          className="danger-btn"
          type="button"
          onClick={clearTrainingArchive}
        >
          删除全部训练记录
        </button>
        <button
          className="danger-btn"
          type="button"
          onClick={() => {
            if (!window.confirm('恢复备份会替换当前本地数据库，确定继续吗？')) return
            window.alert('请到「行情数据管理 → 本地备份」选择具体备份文件后恢复。')
          }}
        >
          恢复备份（去选择文件）
        </button>
      </div>
    </div>
  )
}

export default SettingsPage
