// 线路质量页的计算: 等效延迟, 格子颜色, 经一台主机中转的估算.
// Stat 是一段时间的结果: 平均延迟和抖动(毫秒, 全部丢失时延迟为 null), 丢包(%).
export interface Stat {
  rtt: number | null
  jitter: number | null
  loss: number | null
}

export interface RelayRow {
  id: string
  name: string
  ok: boolean
  // 这台主机自己作为目标时的列(地址:端口), 不是集中管理里的主机时为 null
  column: string | null
  cells: Record<string, Stat>
}

// 等效延迟 = 平均 + 2 × 抖动 + 每 1% 丢包 20 ms; 没有数据或全部丢失时排在最后
export function effective(stats: Stat | null): number {
  if (!stats || stats.rtt == null) return Number.POSITIVE_INFINITY
  return stats.rtt + 2 * (stats.jitter ?? 0) + 20 * (stats.loss ?? 0)
}

// 颜色只看丢包和抖动: 距离远的线路延迟本来就高
export function tone(stats: Stat | null): 'neutral' | 'success' | 'warning' | 'destructive' {
  if (!stats) return 'neutral'
  const loss = stats.loss ?? 0
  const jitter = stats.jitter ?? 0
  if (stats.rtt == null || loss >= 3 || jitter >= 30) return 'destructive'
  if (loss >= 1 || jitter >= 10) return 'warning'
  return 'success'
}

export function formatMs(value: number | null): string {
  if (value == null) return '-'
  return `${value.toFixed(value < 10 ? 1 : 0)} ms`
}

export function formatLoss(value: number | null): string {
  return value == null ? '-' : `${value.toFixed(1)}%`
}

export interface Route {
  key: string
  // 中转主机的名称, 直连时为 null
  via: string | null
  rtt: number
  jitter: number
  loss: number
  score: number
}

// 从 fromId 那台主机到 toKey 那一列: 直连, 以及经每台既是来源又是目标的主机中转(两段延迟相加, 抖动按独立合成, 丢包按两段都要通过).
// 按等效延迟排序, 最多 limit 条.
export function relayRoutes(rows: RelayRow[], columns: { key: string; name: string }[], fromId: string, toKey: string, limit = 10): Route[] {
  const source = rows.find((row) => row.id === fromId)
  if (!source) return []
  const routes: Route[] = []
  const direct = source.cells[toKey]
  if (direct && direct.rtt != null) {
    const stats = { rtt: direct.rtt, jitter: direct.jitter ?? 0, loss: direct.loss ?? 0 }
    routes.push({ key: 'direct', via: null, ...stats, score: effective(stats) })
  }
  for (const relay of rows) {
    if (!relay.ok || relay.id === source.id || !relay.column || relay.column === toKey || relay.column === source.column) continue
    const first = source.cells[relay.column]
    const second = relay.cells[toKey]
    if (!first || !second || first.rtt == null || second.rtt == null) continue
    const stats = {
      rtt: first.rtt + second.rtt,
      jitter: Math.hypot(first.jitter ?? 0, second.jitter ?? 0),
      loss: 100 - (100 - (first.loss ?? 0)) * (1 - (second.loss ?? 0) / 100),
    }
    routes.push({ key: relay.id, via: columns.find((column) => column.key === relay.column)?.name ?? relay.name, ...stats, score: effective(stats) })
  }
  return routes.sort((a, b) => a.score - b.score).slice(0, limit)
}
