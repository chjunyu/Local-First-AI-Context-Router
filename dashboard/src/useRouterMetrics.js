import { useCallback, useEffect, useRef, useState } from 'react'

const EMPTY_SUMMARY = {
  total_requests: 0,
  cache_hits: 0,
  local_routes: 0,
  cloud_routes: 0,
  total_raw_tokens: 0,
  total_sent_tokens: 0,
  total_cloud_tokens_saved: 0,
  overall_savings_pct: 0,
  total_pii_masked: 0,
  recent_events: [],
}

function applyEventToSummary(prev, ev) {
  const total_requests = prev.total_requests + 1
  const cache_hits = prev.cache_hits + (ev.tier === 'CACHE' ? 1 : 0)
  const local_routes = prev.local_routes + (ev.tier === 'LOCAL' ? 1 : 0)
  const cloud_routes = prev.cloud_routes + (ev.tier === 'CLOUD' ? 1 : 0)
  const total_raw_tokens = prev.total_raw_tokens + (ev.raw_tokens || 0)
  const total_sent_tokens = prev.total_sent_tokens + (ev.sent_tokens || 0)
  const total_cloud_tokens_saved = prev.total_cloud_tokens_saved + (ev.cloud_tokens_saved || 0)
  const overall_savings_pct =
    total_raw_tokens > 0
      ? Number(((total_cloud_tokens_saved / total_raw_tokens) * 100).toFixed(2))
      : 0
  const total_pii_masked = prev.total_pii_masked + (ev.pii_masked_count || 0)
  const recent_events = [...prev.recent_events, ev].slice(-50)

  return {
    total_requests,
    cache_hits,
    local_routes,
    cloud_routes,
    total_raw_tokens,
    total_sent_tokens,
    total_cloud_tokens_saved,
    overall_savings_pct,
    total_pii_masked,
    recent_events,
  }
}

export function useRouterMetrics() {
  const [summary, setSummary] = useState(EMPTY_SUMMARY)
  const [wsConnected, setWsConnected] = useState(false)
  const [upstreamMode, setUpstreamMode] = useState('unknown')
  const [runningDemo, setRunningDemo] = useState(false)
  const wsRef = useRef(null)

  const fetchSnapshot = useCallback(async () => {
    try {
      const [sumRes, healthRes] = await Promise.all([
        fetch('/api/metrics/summary'),
        fetch('/health'),
      ])
      if (sumRes.ok) {
        setSummary(await sumRes.json())
      }
      if (healthRes.ok) {
        const h = await healthRes.json()
        setUpstreamMode(h.upstream_mode || 'unknown')
      }
    } catch {
      // Backend might not be up yet
    }
  }, [])

  useEffect(() => {
    fetchSnapshot()
    let retryTimer = null
    let closed = false

    const connect = () => {
      if (closed) return
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const ws = new WebSocket(`${proto}//${window.location.host}/ws/metrics`)
      wsRef.current = ws

      ws.onopen = () => setWsConnected(true)
      ws.onclose = () => {
        setWsConnected(false)
        if (!closed) {
          retryTimer = setTimeout(connect, 2000)
        }
      }
      ws.onerror = () => ws.close()
      ws.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(msg.data)
          if (parsed.type === 'snapshot' && parsed.data) {
            setSummary(parsed.data)
          } else if (parsed.request_id) {
            setSummary((prev) => applyEventToSummary(prev, parsed))
          }
        } catch {
          // ignore malformed frame
        }
      }
    }

    connect()
    return () => {
      closed = true
      if (retryTimer) clearTimeout(retryTimer)
      if (wsRef.current) wsRef.current.close()
    }
  }, [fetchSnapshot])

  const runDemoBurst = useCallback(async () => {
    setRunningDemo(true)
    const demoPrompts = [
      {
        model: 'auto',
        messages: [{ role: 'user', content: '把这句话翻译成英文：端云协同网关真快。' }],
      },
      {
        model: 'auto',
        messages: [
          {
            role: 'user',
            content:
              '请帮我 debug 这段报错日志，联系人: 张三，手机 13812345678，服务器 10.0.0.8，API Key: sk-proj-1234567890abcdef123456\n' +
              Array(8).fill('ERROR timeout connecting to 10.0.0.8').join('\n') +
              '\n```python\nasync def fetch(): pass\n```',
          },
        ],
      },
      {
        model: 'auto',
        messages: [
          {
            role: 'user',
            content:
              '请帮我 debug 这段报错日志，联系人: 李四，手机 13987654321，服务器 10.0.0.9，API Key: sk-proj-abcdef1234567890abcdef\n' +
              Array(8).fill('ERROR timeout connecting to 10.0.0.9').join('\n') +
              '\n```python\nasync def fetch(): pass\n```',
          },
        ],
      },
      {
        model: 'auto',
        messages: [{ role: 'user', content: '把这句话翻译成英文：端云协同网关真快。' }],
      },
    ]

    try {
      for (const payload of demoPrompts) {
        await fetch('/v1/chat/completions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        })
      }
    } finally {
      setRunningDemo(false)
    }
  }, [])

  return { summary, wsConnected, upstreamMode, runningDemo, runDemoBurst }
}
