import { useEffect, useMemo, useState } from 'react'
import { useRouterMetrics } from './useRouterMetrics'

const PLACEHOLDER_SPLIT_RE = /(<(?:SECRET|EMAIL|IDCARD|BANKCARD|PHONE|IPV4|PERSON)_\d+>)/g

function HighlightedText({ text }) {
  if (!text) return <span style={{ color: 'var(--muted)' }}>（空）</span>
  const parts = text.split(PLACEHOLDER_SPLIT_RE)
  return (
    <>
      {parts.map((part, idx) =>
        part.startsWith('<') && part.endsWith('>') && PLACEHOLDER_SPLIT_RE.test(part) ? (
          <span key={idx} className="ph-chip">
            {part}
          </span>
        ) : (
          <span key={idx}>{part}</span>
        ),
      )}
    </>
  )
}

function TokenComparisonChart({ events }) {
  const width = 640
  const height = 180
  const pad = { top: 14, right: 14, bottom: 22, left: 38 }
  const innerW = width - pad.left - pad.right
  const innerH = height - pad.top - pad.bottom

  if (!events.length) {
    return <div className="empty-state">暂无请求数据，点击右上角「发送演示流量」或运行压测脚本。</div>
  }

  const maxVal = Math.max(
    10,
    ...events.map((e) => Math.max(e.raw_tokens || 0, e.sent_tokens || 0)),
  )

  const xFor = (i) =>
    events.length === 1
      ? pad.left + innerW / 2
      : pad.left + (i / (events.length - 1)) * innerW

  const yFor = (v) => pad.top + innerH - (v / maxVal) * innerH

  const rawPoints = events.map((e, i) => `${xFor(i)},${yFor(e.raw_tokens || 0)}`).join(' ')
  const sentPoints = events.map((e, i) => `${xFor(i)},${yFor(e.sent_tokens || 0)}`).join(' ')

  return (
    <svg viewBox={`0 0 ${width} ${height}`} style={{ width: '100%', height: 185, display: 'block' }}>
      {[0, 0.5, 1].map((ratio) => {
        const y = pad.top + innerH * (1 - ratio)
        const val = Math.round(maxVal * ratio)
        return (
          <g key={ratio}>
            <line
              x1={pad.left}
              y1={y}
              x2={width - pad.right}
              y2={y}
              stroke="rgba(139, 155, 180, 0.16)"
              strokeDasharray="3 3"
            />
            <text x={pad.left - 6} y={y + 4} textAnchor="end" fill="#8b9bb4" fontSize="10">
              {val}
            </text>
          </g>
        )
      })}
      <polyline fill="none" stroke="#fb7185" strokeWidth="2.2" points={rawPoints} />
      <polyline fill="none" stroke="#34d399" strokeWidth="2.2" points={sentPoints} />
      {events.map((e, i) => (
        <g key={e.request_id || i}>
          <circle cx={xFor(i)} cy={yFor(e.raw_tokens || 0)} r="3" fill="#fb7185" />
          <circle cx={xFor(i)} cy={yFor(e.sent_tokens || 0)} r="3" fill="#34d399" />
        </g>
      ))}
    </svg>
  )
}

const PRESET_PROMPTS = [
  {
    label: '含完整隐私 (姓名/手机/银行卡/密钥)',
    text: '请帮我分析这条告警：联系人: 张三，手机 13812345678，银行卡 4532015112830366，服务器 10.20.30.40，API Key: sk-proj-demo1234567890abcdef。',
  },
  {
    label: '简单翻译 (走本地 llama3.2:1b)',
    text: '把“端云协同语义路由网关”翻译成英文。',
  },
  {
    label: '复杂报错 + 重复日志 (压缩上云)',
    text:
      '请帮我 debug 这段报错，负责人: 李四，服务器 192.168.1.88，API Key: sk-proj-abcdef1234567890abcdef\n' +
      Array(8).fill('ERROR ConnectionResetError connecting to 192.168.1.88:5432').join('\n') +
      '\n```python\nasync def fetch():\n    raise ConnectionResetError()\n```',
  },
]

export default function App() {
  const { summary, wsConnected, upstreamMode, runningDemo, runDemoBurst } = useRouterMetrics()
  const [selectedId, setSelectedId] = useState(null)
  const [promptInput, setPromptInput] = useState(PRESET_PROMPTS[0].text)
  const [sendingPrompt, setSendingPrompt] = useState(false)
  const [streamReply, setStreamReply] = useState('')
  const [streamError, setStreamError] = useState('')

  const recentDesc = useMemo(
    () => [...(summary.recent_events || [])].reverse(),
    [summary.recent_events],
  )

  useEffect(() => {
    if (!selectedId && recentDesc.length > 0) {
      setSelectedId(recentDesc[0].request_id)
    }
  }, [recentDesc, selectedId])

  const handleSendPlayground = async () => {
    const content = promptInput.trim()
    if (!content || sendingPrompt) return
    setSendingPrompt(true)
    setStreamReply('')
    setStreamError('')

    try {
      const res = await fetch('/v1/chat/completions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: 'auto',
          messages: [{ role: 'user', content }],
          stream: true,
        }),
      })
      if (!res.ok || !res.body) {
        throw new Error(`HTTP ${res.status}`)
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let latestId = null

      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''

        for (const rawLine of lines) {
          const line = rawLine.trim()
          if (!line.startsWith('data:')) continue
          const dataStr = line.slice(5).trim()
          if (dataStr === '[DONE]') continue
          try {
            const parsed = JSON.parse(dataStr)
            if (parsed.id && !latestId) {
              latestId = parsed.id
              setSelectedId(parsed.id)
            }
            const delta = parsed.choices?.[0]?.delta?.content
            if (delta) {
              setStreamReply((prev) => prev + delta)
            }
          } catch {
            // ignore partial JSON line
          }
        }
      }
    } catch (err) {
      setStreamError(err?.message || '请求失败，请检查后端是否已启动')
    } finally {
      setSendingPrompt(false)
    }
  }

  const selectedEvent = useMemo(
    () => recentDesc.find((e) => e.request_id === selectedId) || recentDesc[0] || null,
    [recentDesc, selectedId],
  )

  const localOrCachePct =
    summary.total_requests > 0
      ? (((summary.cache_hits + summary.local_routes) / summary.total_requests) * 100).toFixed(1)
      : '0.0'

  const avgLatency = useMemo(() => {
    const evs = summary.recent_events || []
    if (!evs.length) return '0.0'
    const sum = evs.reduce((acc, e) => acc + (e.latency_ms || 0), 0)
    return (sum / evs.length).toFixed(1)
  }, [summary.recent_events])

  const totalTierCount = Math.max(1, summary.total_requests)

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <h1>Local-First AI Context Router</h1>
          <p>端云协同高压缩语义路由网关 · 实时监控大屏（默认本地模型 llama3.2:1b）</p>
        </div>
        <div className="topbar-actions">
          <span className="status-pill">
            <span className={`dot ${wsConnected ? 'ok' : 'warn'}`} />
            {wsConnected ? 'WebSocket 实时同步中' : '等待后端连接'}
          </span>
          <span className="status-pill">模式: {upstreamMode}</span>
          <button className="btn" onClick={runDemoBurst} disabled={runningDemo}>
            {runningDemo ? '发送中...' : '发送演示流量 (4条)'}
          </button>
        </div>
      </header>

      <section className="card playground-card">
        <div className="card-title">
          <span>实时隐私检测与对话测试 (Privacy Playground)</span>
          <span style={{ fontSize: 12, color: 'var(--muted)', fontWeight: 400 }}>
            输入任意含敏感信息的句子，实时查看脱敏效果与流式还原（Ctrl+Enter 发送）
          </span>
        </div>
        <div className="preset-row">
          {PRESET_PROMPTS.map((p) => (
            <button
              key={p.label}
              type="button"
              className="preset-btn"
              onClick={() => setPromptInput(p.text)}
            >
              {p.label}
            </button>
          ))}
        </div>
        <div className="playground-form">
          <textarea
            className="playground-input"
            value={promptInput}
            onChange={(e) => setPromptInput(e.target.value)}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                handleSendPlayground()
              }
            }}
            placeholder="输入任意文本（可包含姓名、手机号、银行卡、IP、API Key 或报错日志）..."
          />
          <button
            type="button"
            className="btn"
            style={{ minWidth: 132 }}
            onClick={handleSendPlayground}
            disabled={sendingPrompt || !promptInput.trim()}
          >
            {sendingPrompt ? '流式处理中...' : '发送并检测'}
          </button>
        </div>
        {(streamReply || streamError) && (
          <div className="playground-stream-box">
            <div className="pane-label">
              <span>网关流式还原输出 (Live SSE Stream)</span>
              <span>已自动选中下方对比面板</span>
            </div>
            {streamError ? (
              <div style={{ color: 'var(--rose)', fontSize: 13 }}>{streamError}</div>
            ) : (
              <div className="pane-content" style={{ maxHeight: 150 }}>
                {streamReply}
              </div>
            )}
          </div>
        )}
      </section>

      <section className="kpi-grid">
        <div className="card">
          <div className="kpi-label">云端 Token 节省率</div>
          <div className="kpi-value" style={{ color: 'var(--green)' }}>
            {summary.overall_savings_pct}%
          </div>
          <div className="kpi-sub">
            已省 {summary.total_cloud_tokens_saved.toLocaleString()} / 基准{' '}
            {summary.total_raw_tokens.toLocaleString()} tokens
          </div>
        </div>

        <div className="card">
          <div className="kpi-label">PII 隐私拦截数</div>
          <div className="kpi-value" style={{ color: 'var(--amber)' }}>
            {summary.total_pii_masked}
          </div>
          <div className="kpi-sub">云端敏感信息零泄露（本地 Vault 自动脱敏/还原）</div>
        </div>

        <div className="card">
          <div className="kpi-label">本地 + 缓存零成本命中</div>
          <div className="kpi-value" style={{ color: 'var(--purple)' }}>
            {localOrCachePct}%
          </div>
          <div className="kpi-sub">
            缓存 {summary.cache_hits} · 本地 {summary.local_routes} · 云端 {summary.cloud_routes}
          </div>
        </div>

        <div className="card">
          <div className="kpi-label">平均端到端延迟</div>
          <div className="kpi-value" style={{ color: 'var(--accent)' }}>
            {avgLatency} ms
          </div>
          <div className="kpi-sub">共处理 {summary.total_requests} 次 OpenAI 兼容请求</div>
        </div>
      </section>

      <section className="charts-grid">
        <div className="card">
          <div className="card-title">
            <span>直连云端 vs 网关实发 Token 实时曲线</span>
            <div className="legend">
              <span className="legend-item">
                <span className="swatch" style={{ background: '#fb7185' }} />
                直连云端基准 (Raw)
              </span>
              <span className="legend-item">
                <span className="swatch" style={{ background: '#34d399' }} />
                网关实发 (Sent)
              </span>
            </div>
          </div>
          <TokenComparisonChart events={summary.recent_events || []} />
        </div>

        <div className="card">
          <div className="card-title">
            <span>路由层级分布</span>
          </div>
          <div className="tier-bars">
            {[
              { label: 'Tier 0 · 语义缓存 (CACHE)', count: summary.cache_hits, color: 'var(--purple)' },
              { label: 'Tier 1 · 本地 llama3.2:1b (LOCAL)', count: summary.local_routes, color: 'var(--green)' },
              { label: 'Tier 2 · 压缩上云 (CLOUD)', count: summary.cloud_routes, color: 'var(--accent)' },
            ].map((item) => {
              const pct = summary.total_requests
                ? Math.round((item.count / totalTierCount) * 100)
                : 0
              return (
                <div key={item.label}>
                  <div className="tier-row-head">
                    <span>{item.label}</span>
                    <span>
                      {item.count} ({pct}%)
                    </span>
                  </div>
                  <div className="bar-track">
                    <div
                      className="bar-fill"
                      style={{ width: `${pct}%`, background: item.color }}
                    />
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      </section>

      <section className="main-split">
        <div className="card">
          <div className="card-title">
            <span>实时请求路由日志（点击行查看脱敏对比）</span>
          </div>
          <div className="table-wrap">
            {recentDesc.length === 0 ? (
              <div className="empty-state">暂无请求记录</div>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>层级</th>
                    <th>模型</th>
                    <th>Token (Raw → Sent)</th>
                    <th>省流</th>
                    <th>PII</th>
                    <th>延迟</th>
                  </tr>
                </thead>
                <tbody>
                  {recentDesc.map((ev) => (
                    <tr
                      key={ev.request_id}
                      className={`clickable ${
                        selectedEvent?.request_id === ev.request_id ? 'selected' : ''
                      }`}
                      onClick={() => setSelectedId(ev.request_id)}
                    >
                      <td>
                        <span className={`badge ${ev.tier}`}>{ev.tier}</span>
                      </td>
                      <td>{ev.target_model}</td>
                      <td>
                        {ev.raw_tokens} → {ev.sent_tokens}
                      </td>
                      <td style={{ color: 'var(--green)', fontWeight: 600 }}>{ev.savings_pct}%</td>
                      <td>{ev.pii_masked_count}</td>
                      <td>{ev.latency_ms} ms</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>

        <div className="card">
          <div className="card-title">
            <span>脱敏前后对比面板 (PII & Context Inspector)</span>
            {selectedEvent && (
              <span className={`badge ${selectedEvent.tier}`}>{selectedEvent.request_id}</span>
            )}
          </div>

          {!selectedEvent ? (
            <div className="empty-state">选择左侧一条请求以查看脱敏前后对比</div>
          ) : (
            <div className="inspector-box">
              <div className="reason-list">
                {(selectedEvent.route_reasons || []).map((r, i) => (
                  <span key={i} className="reason-pill">
                    {r}
                  </span>
                ))}
                {selectedEvent.compression_applied && (
                  <span className="reason-pill" style={{ color: 'var(--green)' }}>
                    已触发上下文压缩
                  </span>
                )}
              </div>

              <div className="pane">
                <div className="pane-label">
                  <span>1. 本地原始输入 (Raw Local Input)</span>
                  <span>{selectedEvent.raw_tokens} tokens</span>
                </div>
                <div className="pane-content">{selectedEvent.raw_preview || '（无预览）'}</div>
              </div>

              <div className="pane">
                <div className="pane-label">
                  <span>2. 云端可见脱敏文本 (Cloud-Visible Masked)</span>
                  <span>拦截 {selectedEvent.pii_masked_count} 项</span>
                </div>
                <div className="pane-content">
                  <HighlightedText text={selectedEvent.masked_preview} />
                </div>
              </div>

              <div className="pane">
                <div className="pane-label">
                  <span>3. 本地流式还原输出 (Rehydrated Reply)</span>
                  <span>{selectedEvent.latency_ms} ms</span>
                </div>
                <div className="pane-content">{selectedEvent.rehydrated_preview || '（无预览）'}</div>
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  )
}
