<script setup lang="ts">
import { Download, Globe, Plus, RefreshCw, Send, Signal, Trash2, Upload } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import ActionMenu from '@/components/app/ActionMenu.vue'
import AlertBanner from '@/components/app/AlertBanner.vue'
import AppDialog from '@/components/app/AppDialog.vue'
import CardGrid from '@/components/app/CardGrid.vue'
import CheckboxField from '@/components/app/CheckboxField.vue'
import ConfirmDialog from '@/components/app/ConfirmDialog.vue'
import DataTable from '@/components/app/DataTable.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import FileUpload from '@/components/app/FileUpload.vue'
import FormActions from '@/components/app/FormActions.vue'
import FormField from '@/components/app/FormField.vue'
import InfoTip from '@/components/app/InfoTip.vue'
import InlineGroup from '@/components/app/InlineGroup.vue'
import LoadingState from '@/components/app/LoadingState.vue'
import PageHeader from '@/components/app/PageHeader.vue'
import PageSection from '@/components/app/PageSection.vue'
import PaginationBar from '@/components/app/PaginationBar.vue'
import SegmentedControl from '@/components/app/SegmentedControl.vue'
import SelectMenu from '@/components/app/SelectMenu.vue'
import Sparkline from '@/components/app/Sparkline.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import TrendChart from '@/components/app/TrendChart.vue'
import UnderlineTabs from '@/components/app/UnderlineTabs.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import AdminVerify from '@/components/vps/AdminVerify.vue'
import { ApiError, api, isSignedOut } from '@/lib/api'
import { errorText as requestErrorText, fieldError, shownInline } from '@/lib/errors'
import { type Stat, effective, formatLoss, formatMs, relayRoutes, tone } from '@/lib/latency'
import { hourLabel } from '@/lib/monitor'
import { useSecurePage } from '@/lib/secure-page'
import { showToast } from '@/lib/toast'

// 线路质量: 两个标签页, 共用上面的时间范围(1 小时, 24 小时, 7 天, 晚高峰 = 最近 7 天每天 20 到 24 点, 按浏览器时区).
// 本机: 测量目标表(按等效延迟排序, 每分钟刷新), 点名称看详情(24 小时延迟和丢包, 7 天按小时平均), 添加, 编辑, 删除, 从集中管理导入.
// Clash 节点: 导入 Clash 配置的 proxies, 测入口(连接节点服务器)和完整线路(经节点访问测试地址, 每分钟一次).
// 全部主机: 和集中管理一样要验证管理员密码. 来源 × 目标的矩阵(格子是平均延迟, 颜色看丢包和抖动), 中转建议, 下发测量目标.
type Range = 'hour' | 'day' | 'week' | 'peak'
interface Target {
  id: string
  name: string
  host: string
  port: number
  address: string
  source: 'local' | 'fleet'
  stats: (Stat & { min: number | null; max: number | null; sent: number }) | null
  spark: number[]
}
interface Detail { slots: [number, number | null, number | null, number | null, number | null][]; hours: [number, number | null, number | null][] }
interface MatrixRow { id: string; name: string; local: boolean; ok: boolean; error?: string; column: string | null; cells: Record<string, Stat> }
interface Matrix { columns: { key: string; name: string }[]; rows: MatrixRow[] }
interface FleetHost { id: string; name: string; address: string; private: boolean }
type ClashStat = Stat & { min: number | null; max: number | null; sent: number }
interface ClashNode { id: string; name: string; type: string; address: string; supported: boolean; entry: ClashStat | null; route: ClashStat | null; spark: number[] }
interface ClashData { nodes: ClashNode[]; url: string; engine: 'idle' | 'missing' | 'failed' | 'starting' | 'ready' }
interface DetailTarget { id: string; name: string; address: string; kind: 'entry' | 'route' }

const PAGE = 50
const { t, te, locale } = useI18n()
const tab = ref<'local' | 'clash' | 'all'>('local')
const range = ref<Range>('day')
// 浏览器时区, 服务器按它划分晚高峰和按小时平均(分钟, 东正西负)
const tz = -new Date().getTimezoneOffset()
const tabs = computed(() => [
  { value: 'local', label: t('vps.latency.local') },
  { value: 'clash', label: t('vps.latency.clash.tab') },
  { value: 'all', label: t('vps.latency.all') },
])
const ranges = computed(() => (['hour', 'day', 'week', 'peak'] as const).map((value) => ({ value, label: t(`vps.latency.window.${value}`) })))
const codeText = (code: string) => (te(`vps.latency.error.${code}`) ? t(`vps.latency.error.${code}`) : undefined)
const clashCode = (code: string) => (te(`vps.latency.clash.error.${code}`) ? t(`vps.latency.clash.error.${code}`) : codeText(code))
const statText = (stats: Stat | null) => (!stats ? t('vps.latency.noData') : stats.rtt == null ? t('vps.latency.allLost') : formatMs(stats.rtt))
const cellTitle = (stats: Stat) => t('vps.latency.cellTitle', { rtt: formatMs(stats.rtt), jitter: formatMs(stats.jitter), loss: formatLoss(stats.loss) })

// ---------- 本机 ----------
const targets = ref<Target[]>()
const page = ref(1)
let timer: ReturnType<typeof setTimeout> | undefined
// 离开页面后不再安排刷新(请求可能在离开后才返回)
let alive = true

async function load() {
  clearTimeout(timer)
  try {
    targets.value = (await api<{ targets: Target[] }>(`latency?window=${range.value}&tz=${tz}`)).targets
  } catch (error) {
    if (isSignedOut(error)) return
    showToast(requestErrorText(error, { codes: codeText }), 'destructive')
  }
  if (alive) timer = setTimeout(refresh, 60000)
}
function refresh() {
  if (tab.value === 'local') void load()
  else if (tab.value === 'clash') void loadClash()
  else void loadMatrix()
}
onMounted(load)
onBeforeUnmount(() => {
  alive = false
  clearTimeout(timer)
})
watch(range, refresh)
watch(tab, refresh)

const localRows = computed(() =>
  [...(targets.value ?? [])]
    .sort((a, b) => effective(a.stats) - effective(b.stats))
    .slice((page.value - 1) * PAGE, page.value * PAGE)
    .map((row) => ({
      ...row,
      rtt: row.stats?.rtt ?? null,
      jitter: row.stats?.jitter ?? null,
      loss: row.stats?.loss ?? null,
      score: row.stats && row.stats.rtt != null ? effective(row.stats) : null,
    })),
)
const localColumns = computed(() => [
  { key: 'name', label: t('vps.latency.target') },
  { key: 'address', label: t('vps.latency.address'), mono: true },
  { key: 'rtt', label: t('vps.latency.rtt'), align: 'end' as const, mono: true, sortable: true },
  { key: 'jitter', label: t('vps.latency.jitter'), align: 'end' as const, mono: true, sortable: true },
  { key: 'loss', label: t('vps.latency.loss'), align: 'end' as const, mono: true, sortable: true },
  { key: 'score', label: t('vps.latency.score'), align: 'end' as const, mono: true, sortable: true },
  { key: 'spark', label: t('vps.latency.spark') },
  { key: 'actions', label: t('vps.common.actions'), align: 'end' as const },
])
const menu = computed(() => [
  { key: 'details', label: t('vps.latency.details') },
  { key: 'edit', label: t('vps.latency.edit') },
  { key: 'remove', label: t('vps.latency.remove'), danger: true },
])
function choose(row: Target, key: string) {
  if (key === 'details') void openDetail({ id: row.id, name: row.name, address: row.address, kind: 'entry' })
  else if (key === 'edit') openForm(row)
  else removing.value = row
}

// 详情
const detailTarget = ref<DetailTarget | null>(null)
const detail = ref<Detail>()
const detailOpen = computed({ get: () => detailTarget.value !== null, set: (value) => { if (!value) detailTarget.value = null } })
async function openDetail(row: DetailTarget) {
  detail.value = undefined
  detailTarget.value = row
  try {
    detail.value = await api<Detail>(`latency/detail?id=${encodeURIComponent(row.id)}&tz=${tz}&kind=${row.kind}`)
  } catch (error) {
    if (!isSignedOut(error)) showToast(requestErrorText(error, { codes: codeText }), 'destructive')
  }
}
// 图里只画有数据的时段(刚开始测量时只有最近一段)
const slots = computed(() => (detail.value?.slots ?? []).filter((slot) => slot[4] != null))
const slotLabels = computed(() => slots.value.map((slot) => hourLabel(slot[0], locale.value)))
const latencySeries = computed(() => {
  const answered = slots.value.filter((slot) => slot[1] != null)
  return answered.length === slots.value.length
    ? [
        { name: t('vps.latency.avg'), values: slots.value.map((slot) => slot[1] ?? 0) },
        { name: t('vps.latency.min'), values: slots.value.map((slot) => slot[2] ?? 0) },
        { name: t('vps.latency.max'), values: slots.value.map((slot) => slot[3] ?? 0) },
      ]
    : [{ name: t('vps.latency.avg'), values: slots.value.map((slot) => slot[1] ?? 0) }]
})
const lossSeries = computed(() => [{ name: t('vps.latency.loss'), values: slots.value.map((slot) => slot[4] ?? 0) }])
const hours = computed(() => (detail.value?.hours ?? []).filter((hour) => hour[1] != null))
const hourLabels = computed(() => hours.value.map((hour) => `${String(hour[0]).padStart(2, '0')}:00`))
const hourSeries = computed(() => [{ name: t('vps.latency.rtt'), values: hours.value.map((hour) => hour[1] ?? 0) }])

// 添加和编辑
const formOpen = ref(false)
const form = ref({ id: '', name: '', address: '' })
const formFailure = ref<unknown>()
const busy = ref(false)
const formLabels = computed(() => ({ name: t('vps.latency.name'), address: t('vps.latency.address') }))
const formInvalid = (field: string) => fieldError(formFailure.value, field, { codes: codeText })
const formAlert = computed(() => (formFailure.value && !shownInline(formFailure.value, formLabels.value) ? requestErrorText(formFailure.value, { codes: codeText, labels: formLabels.value }) : ''))
function openForm(row?: Target) {
  form.value = row ? { id: row.id, name: row.name, address: row.address } : { id: '', name: '', address: '' }
  formFailure.value = undefined
  formOpen.value = true
}
async function saveForm() {
  busy.value = true
  formFailure.value = undefined
  try {
    const { id, name, address } = form.value
    await api(id ? 'latency/edit' : 'latency/add', { method: 'POST', body: id ? { id, name, address } : { name, address } })
    formOpen.value = false
    showToast(t(id ? 'vps.latency.saved' : 'vps.latency.added', { name }), 'success')
    await load()
  } catch (error) {
    if (!isSignedOut(error)) formFailure.value = error
  } finally {
    busy.value = false
  }
}

// 删除
const removing = ref<Target | null>(null)
async function remove() {
  const row = removing.value
  if (!row) return
  try {
    await api('latency/delete', { method: 'POST', body: { id: row.id } })
    showToast(t('vps.latency.removed', { name: row.name }), 'success')
    await load()
  } catch (error) {
    if (!isSignedOut(error)) showToast(requestErrorText(error, { codes: codeText }), 'destructive')
  }
}
// 确认对话框先关闭再发出 confirm: 关闭时先不清空要操作的对象, 等 confirm 处理完再清
function clearLater(clear: () => void) {
  setTimeout(clear)
}

// ---------- Clash 节点 ----------
const clash = ref<ClashData>()
async function loadClash() {
  clearTimeout(timer)
  try {
    clash.value = await api<ClashData>(`latency/clash?window=${range.value}&tz=${tz}`)
  } catch (error) {
    if (isSignedOut(error)) return
    showToast(requestErrorText(error, { codes: clashCode }), 'destructive')
  }
  if (alive) timer = setTimeout(refresh, 60000)
}
// 能测完整线路的按完整线路排, 只测入口的按入口排在后面
const clashRows = computed(() =>
  [...(clash.value?.nodes ?? [])]
    .sort((a, b) => Number(!a.supported) - Number(!b.supported) || effective(a.supported ? a.route : a.entry) - effective(b.supported ? b.route : b.entry))
    .map((node) => ({
      ...node,
      jitter: node.route?.jitter ?? null,
      loss: node.route?.loss ?? null,
      score: node.route && node.route.rtt != null ? effective(node.route) : null,
    })),
)
const clashColumns = computed(() => [
  { key: 'name', label: t('vps.latency.clash.node') },
  { key: 'type', label: t('vps.latency.clash.type') },
  { key: 'entry', label: t('vps.latency.clash.entry'), align: 'end' as const, mono: true },
  { key: 'route', label: t('vps.latency.clash.route'), align: 'end' as const, mono: true },
  { key: 'jitter', label: t('vps.latency.jitter'), align: 'end' as const, mono: true, sortable: true },
  { key: 'loss', label: t('vps.latency.loss'), align: 'end' as const, mono: true, sortable: true },
  { key: 'score', label: t('vps.latency.score'), align: 'end' as const, mono: true, sortable: true },
  { key: 'spark', label: t('vps.latency.spark') },
  { key: 'actions', label: t('vps.common.actions'), align: 'end' as const },
])
const clashMenu = (node: ClashNode) => [
  ...(node.supported ? [{ key: 'route', label: t('vps.latency.clash.routeDetails') }] : []),
  { key: 'entry', label: t('vps.latency.clash.entryDetails') },
  { key: 'remove', label: t('vps.latency.remove'), danger: true },
]
function chooseClash(node: ClashNode, key: string) {
  if (key === 'remove') removingNode.value = node
  else void openDetail({ id: node.id, name: node.name, address: node.address, kind: key === 'route' ? 'route' : 'entry' })
}
const engineNote = computed(() => {
  const engine = clash.value?.engine
  return engine === 'missing' ? t('vps.latency.clash.engineMissing') : engine === 'failed' ? t('vps.latency.clash.engineFailed') : ''
})

// 导入: 选文件会把内容填进文本框, 也可以直接粘贴
const clashImportOpen = ref(false)
const clashFiles = ref<File[]>([])
const clashText = ref('')
const clashFailure = ref<unknown>()
const clashLabels = computed(() => ({ text: t('vps.latency.clash.text') }))
// 配置内容最多 2 MB(和服务器一样按字符数), 超过的不发送
const TEXT_LIMIT = 2 * 1024 * 1024
const clashTooLong = computed(() => clashText.value.length > TEXT_LIMIT)
const clashInvalid = computed(() => (clashTooLong.value ? t('vps.latency.clash.error.text_too_long') : fieldError(clashFailure.value, 'text', { codes: clashCode })))
const clashAlert = computed(() => (clashFailure.value && !shownInline(clashFailure.value, clashLabels.value) ? requestErrorText(clashFailure.value, { codes: clashCode, labels: clashLabels.value }) : ''))
watch(clashFiles, async (files) => {
  if (files[0]) clashText.value = await files[0].text()
})
function openClashImport() {
  clashFiles.value = []
  clashText.value = ''
  clashFailure.value = undefined
  clashImportOpen.value = true
}
async function runClashImport() {
  busy.value = true
  clashFailure.value = undefined
  try {
    const value = await api<{ added: number; updated: number; unsupported: number }>('latency/clash/import', { method: 'POST', body: { text: clashText.value } })
    clashImportOpen.value = false
    const n = value.added + value.updated
    showToast(value.unsupported ? t('vps.latency.clash.importedSome', { n, m: value.unsupported }) : t('vps.latency.clash.imported', { n }), 'success')
    await loadClash()
  } catch (error) {
    if (!isSignedOut(error)) clashFailure.value = error
  } finally {
    busy.value = false
  }
}

// 测试地址
const urlOpen = ref(false)
const testUrl = ref('')
const urlFailure = ref<unknown>()
const urlInvalid = computed(() => fieldError(urlFailure.value, 'url', { codes: clashCode }))
const urlLabels = computed(() => ({ url: t('vps.latency.clash.testUrl') }))
const urlAlert = computed(() => (urlFailure.value && !shownInline(urlFailure.value, urlLabels.value) ? requestErrorText(urlFailure.value, { codes: clashCode, labels: urlLabels.value }) : ''))
function openUrl() {
  testUrl.value = clash.value?.url ?? ''
  urlFailure.value = undefined
  urlOpen.value = true
}
async function saveUrl() {
  busy.value = true
  urlFailure.value = undefined
  try {
    await api('latency/clash/settings', { method: 'POST', body: { url: testUrl.value } })
    urlOpen.value = false
    showToast(t('vps.latency.clash.saved'), 'success')
    await loadClash()
  } catch (error) {
    if (!isSignedOut(error)) urlFailure.value = error
  } finally {
    busy.value = false
  }
}

// 删除一个节点, 清空全部
const removingNode = ref<ClashNode | null>(null)
const clearing = ref(false)
async function removeClash(all: boolean) {
  const node = removingNode.value
  try {
    await api('latency/clash/delete', { method: 'POST', body: all ? { all: true } : { id: node?.id } })
    showToast(all ? t('vps.latency.clash.cleared') : t('vps.latency.removed', { name: node?.name ?? '' }), 'success')
    await loadClash()
  } catch (error) {
    if (!isSignedOut(error)) showToast(requestErrorText(error, { codes: clashCode }), 'destructive')
  }
}

// ---------- 集中管理(导入, 矩阵, 下发): 和集中管理页一样要验证管理员密码 ----------
const { state, guard } = useSecurePage()
const fleetHosts = ref<FleetHost[]>([])
const picked = ref<Record<string, boolean>>({})
async function loadFleet() {
  const value = await guard(() => api<{ hosts: FleetHost[] }>('latency/fleet'), codeText)
  if (!value) {
    // 需要验证时转到"全部主机", 那里显示密码验证
    if (state.value === 'verify' || state.value === 'ip') tab.value = 'all'
    return false
  }
  fleetHosts.value = value.hosts
  picked.value = Object.fromEntries(value.hosts.map((host) => [host.id, !host.private]))
  return true
}
const pickedIds = computed(() => fleetHosts.value.filter((host) => picked.value[host.id]).map((host) => host.id))

const importOpen = ref(false)
async function openImport() {
  if (await loadFleet()) importOpen.value = true
}
async function runImport() {
  busy.value = true
  const value = await guard(() => api<{ added: number }>('latency/import', { method: 'POST', body: { ids: pickedIds.value } }), codeText)
  busy.value = false
  if (!value) return
  importOpen.value = false
  showToast(t('vps.latency.importDone', { n: value.added }), 'success')
  await load()
}

const matrix = ref<Matrix>()
const matrixBusy = ref(false)
// 读不到矩阵(如集中管理已关闭)时整块显示原因, 不另弹提示
const matrixError = ref('')
async function loadMatrix(force = false) {
  clearTimeout(timer)
  matrixBusy.value = force
  try {
    matrix.value = await api<Matrix>(`latency/matrix?window=${range.value}&tz=${tz}${force ? '&refresh=1' : ''}`)
    matrixError.value = ''
    state.value = 'ready'
    if (alive) timer = setTimeout(refresh, 60000)
  } catch (error) {
    if (error instanceof ApiError && error.code === 'security_required') state.value = 'verify'
    else if (error instanceof ApiError && error.code === 'password_session_required') state.value = 'ip'
    else if (!isSignedOut(error)) {
      state.value = 'ready'
      matrixError.value = requestErrorText(error, { codes: codeText })
    }
  } finally {
    matrixBusy.value = false
  }
}
function verified() {
  state.value = 'loading'
  void loadMatrix()
}

const matrixColumns = computed(() => [
  { key: 'source', label: t('vps.latency.source') },
  ...(matrix.value?.columns ?? []).map((column) => ({ key: `c:${column.key}`, label: column.name, align: 'end' as const, mono: true })),
])
const matrixRows = computed(() =>
  (matrix.value?.rows ?? []).map((row): Record<string, unknown> => ({
    id: row.id,
    source: row.name,
    row,
    ...Object.fromEntries((matrix.value?.columns ?? []).map((column) => [`c:${column.key}`, row.cells[column.key] ?? null])),
  })),
)
const hasResults = computed(() => (matrix.value?.rows ?? []).some((row) => Object.keys(row.cells).length))

// 中转建议
const from = ref<string>()
const to = ref<string>()
const fromOptions = computed(() => (matrix.value?.rows ?? []).filter((row) => row.ok && Object.keys(row.cells).length).map((row) => ({ value: row.id, label: row.name })))
const toOptions = computed(() => {
  const source = matrix.value?.rows.find((row) => row.id === from.value)
  return (matrix.value?.columns ?? []).map((column) => ({ value: column.key, label: column.name, disabled: column.key === source?.column }))
})
watch(fromOptions, (options) => {
  if (!options.some((option) => option.value === from.value)) from.value = options[0]?.value
})
watch(toOptions, (options) => {
  if (!options.some((option) => option.value === to.value && !option.disabled)) to.value = options.find((option) => !option.disabled)?.value
})
const routes = computed(() => {
  if (!matrix.value || !from.value || !to.value) return []
  return relayRoutes(matrix.value.rows, matrix.value.columns, from.value, to.value).map((route, index) => ({
    ...route,
    best: index === 0,
    label: route.via ? t('vps.latency.via', { name: route.via }) : t('vps.latency.direct'),
  }))
})
const routeColumns = computed(() => [
  { key: 'label', label: t('vps.latency.route') },
  { key: 'rtt', label: t('vps.latency.rtt'), align: 'end' as const, mono: true },
  { key: 'jitter', label: t('vps.latency.jitter'), align: 'end' as const, mono: true },
  { key: 'loss', label: t('vps.latency.loss'), align: 'end' as const, mono: true },
  { key: 'score', label: t('vps.latency.score'), align: 'end' as const, mono: true },
])

// 下发测量目标
const pushOpen = ref(false)
const pushFailed = ref<string[]>([])
async function openPush() {
  if (await loadFleet()) pushOpen.value = true
}
async function runPush() {
  busy.value = true
  const value = await guard(() => api<{ results: Record<string, { ok: boolean; error?: string }> }>('latency/push', { method: 'POST', body: { ids: pickedIds.value } }), codeText)
  busy.value = false
  if (!value) return
  pushOpen.value = false
  const names = (id: string) => (id === 'local' ? t('vps.latency.local') : (fleetHosts.value.find((host) => host.id === id)?.name ?? id))
  const entries = Object.entries(value.results)
  pushFailed.value = entries.filter(([, result]) => !result.ok).map(([id, result]) => `${names(id)} (${codeText(result.error ?? '') ?? result.error})`)
  showToast(t('vps.latency.pushDone', { n: entries.filter(([, result]) => result.ok).length }), 'success')
  await loadMatrix(true)
}
const errorFor = (row: MatrixRow) => codeText(row.error ?? '') ?? row.error ?? ''
</script>

<template>
  <CardGrid>
    <PageHeader :title="t('vps.latency.title')" :description="t('vps.latency.description')" />

    <PageSection :cols="4">
      <UnderlineTabs v-model="tab" :label="t('vps.latency.scope')" :tabs="tabs" />
      <SegmentedControl v-model="range" :label="t('vps.latency.windowLabel')" :options="ranges" />
      <p v-if="range === 'peak'" class="text-sm text-muted-foreground">{{ t('vps.latency.peakNote') }}</p>
    </PageSection>

    <template v-if="tab === 'local'">
      <PageSection v-if="!targets" :cols="4">
        <LoadingState />
      </PageSection>
      <PageSection v-else-if="!targets.length" :cols="4">
        <EmptyState :icon="Signal" :title="t('vps.latency.emptyTitle')" :description="t('vps.latency.emptyHelp')" />
        <FormActions>
          <Button variant="outline" @click="openImport"><Download aria-hidden="true" />{{ t('vps.latency.import') }}</Button>
          <Button @click="openForm()"><Plus aria-hidden="true" />{{ t('vps.latency.add') }}</Button>
        </FormActions>
      </PageSection>
      <PageSection v-else :cols="4" :title="t('vps.latency.targets')" :description="t('vps.latency.targetsNote')">
        <DataTable long :columns="localColumns" :rows="localRows" row-key="id" :caption="t('vps.latency.targets')" :empty="t('vps.latency.emptyTitle')">
          <template #cell-name="{ row }">
            <InlineGroup>
              {{ row.name }}
              <StatusBadge v-if="row.source === 'fleet'">{{ t('vps.latency.synced') }}</StatusBadge>
            </InlineGroup>
          </template>
          <template #cell-rtt="{ row }">
            <StatusBadge :tone="tone((row as unknown as Target).stats)">{{ statText((row as unknown as Target).stats) }}</StatusBadge>
          </template>
          <template #cell-jitter="{ row }">{{ row.jitter == null ? '-' : formatMs(Number(row.jitter)) }}</template>
          <template #cell-loss="{ row }">{{ row.loss == null ? '-' : formatLoss(Number(row.loss)) }}</template>
          <template #cell-score="{ row }">{{ row.score == null ? '-' : formatMs(Number(row.score)) }}</template>
          <template #cell-spark="{ row }">
            <Sparkline v-if="(row.spark as number[]).length > 1" :values="row.spark as number[]" :label="`${row.name} ${t('vps.latency.spark')}`" />
            <template v-else>-</template>
          </template>
          <template #cell-actions="{ row }">
            <ActionMenu icon-only :label="t('vps.common.actionsFor', { name: String(row.name) })" :items="menu" @select="choose(row as unknown as Target, $event)" />
          </template>
        </DataTable>
        <PaginationBar v-if="targets.length > PAGE" v-model="page" :total="targets.length" :page-size="PAGE" />
        <p class="text-sm text-muted-foreground">
          {{ t('vps.latency.scoreHelp') }}
          <InfoTip :label="t('vps.latency.score')" :text="t('vps.latency.scoreTip')" />
        </p>
        <FormActions>
          <Button variant="outline" @click="openImport"><Download aria-hidden="true" />{{ t('vps.latency.import') }}</Button>
          <Button @click="openForm()"><Plus aria-hidden="true" />{{ t('vps.latency.add') }}</Button>
        </FormActions>
      </PageSection>
    </template>

    <template v-else-if="tab === 'clash'">
      <PageSection v-if="!clash" :cols="4">
        <LoadingState />
      </PageSection>
      <PageSection v-else-if="!clash.nodes.length" :cols="4">
        <EmptyState :icon="Signal" :title="t('vps.latency.clash.emptyTitle')" :description="t('vps.latency.clash.emptyHelp')" />
        <FormActions>
          <Button @click="openClashImport"><Upload aria-hidden="true" />{{ t('vps.latency.clash.import') }}</Button>
        </FormActions>
      </PageSection>
      <PageSection v-else :cols="4" :title="t('vps.latency.clash.nodes')" :description="t('vps.latency.clash.nodesNote')">
        <AlertBanner v-if="engineNote" tone="warning">{{ engineNote }}</AlertBanner>
        <DataTable long :columns="clashColumns" :rows="clashRows" row-key="id" :caption="t('vps.latency.clash.nodes')" :empty="t('vps.latency.clash.emptyTitle')">
          <template #cell-name="{ row }">
            <InlineGroup>
              {{ row.name }}
              <StatusBadge v-if="!row.supported" :title="t('vps.latency.clash.entryOnlyTip')">{{ t('vps.latency.clash.entryOnly') }}</StatusBadge>
            </InlineGroup>
          </template>
          <template #cell-entry="{ row }">
            <StatusBadge :tone="tone((row as unknown as ClashNode).entry)">{{ statText((row as unknown as ClashNode).entry) }}</StatusBadge>
          </template>
          <template #cell-route="{ row }">
            <StatusBadge v-if="row.supported" :tone="tone((row as unknown as ClashNode).route)">{{ statText((row as unknown as ClashNode).route) }}</StatusBadge>
            <template v-else>-</template>
          </template>
          <template #cell-jitter="{ row }">{{ row.jitter == null ? '-' : formatMs(Number(row.jitter)) }}</template>
          <template #cell-loss="{ row }">{{ row.loss == null ? '-' : formatLoss(Number(row.loss)) }}</template>
          <template #cell-score="{ row }">{{ row.score == null ? '-' : formatMs(Number(row.score)) }}</template>
          <template #cell-spark="{ row }">
            <Sparkline v-if="(row.spark as number[]).length > 1" :values="row.spark as number[]" :label="`${row.name} ${t('vps.latency.spark')}`" />
            <template v-else>-</template>
          </template>
          <template #cell-actions="{ row }">
            <ActionMenu icon-only :label="t('vps.common.actionsFor', { name: String(row.name) })" :items="clashMenu(row as unknown as ClashNode)" @select="chooseClash(row as unknown as ClashNode, $event)" />
          </template>
        </DataTable>
        <p class="text-sm text-muted-foreground">
          {{ t('vps.latency.scoreHelp') }}
          <InfoTip :label="t('vps.latency.score')" :text="t('vps.latency.scoreTip')" />
        </p>
        <FormActions>
          <Button variant="outline" @click="clearing = true"><Trash2 aria-hidden="true" />{{ t('vps.latency.clash.clear') }}</Button>
          <Button variant="outline" @click="openUrl"><Globe aria-hidden="true" />{{ t('vps.latency.clash.testUrl') }}</Button>
          <Button @click="openClashImport"><Upload aria-hidden="true" />{{ t('vps.latency.clash.import') }}</Button>
        </FormActions>
      </PageSection>
    </template>

    <template v-else>
      <PageSection v-if="state === 'loading'" :cols="4">
        <LoadingState />
      </PageSection>
      <AdminVerify v-else-if="state === 'verify' || state === 'ip'" :ip-only="state === 'ip'" @verified="verified" />
      <PageSection v-else-if="matrixError" :cols="4">
        <AlertBanner tone="warning">{{ matrixError }}</AlertBanner>
      </PageSection>
      <template v-else-if="matrix">
        <PageSection :cols="4" :title="t('vps.latency.matrix')" :description="t('vps.latency.matrixNote')">
          <AlertBanner v-if="pushFailed.length" tone="destructive">{{ t('vps.latency.pushFailed', { names: pushFailed.join(', ') }) }}</AlertBanner>
          <EmptyState v-if="!hasResults" :icon="Signal" :title="t('vps.latency.matrixEmpty')" :description="t('vps.latency.matrixEmptyHelp')" />
          <DataTable v-else :columns="matrixColumns" :rows="matrixRows" row-key="id" :caption="t('vps.latency.matrix')" :empty="t('vps.latency.matrixEmpty')">
            <template #cell-source="{ row }">
              <InlineGroup>
                {{ row.source }}
                <StatusBadge v-if="!(row.row as MatrixRow).ok" tone="destructive">{{ errorFor(row.row as MatrixRow) }}</StatusBadge>
              </InlineGroup>
            </template>
            <template v-for="column in matrix.columns" :key="column.key" #[`cell-c:${column.key}`]="{ value }">
              <StatusBadge v-if="value" :tone="tone(value as Stat)" :title="cellTitle(value as Stat)">{{ statText(value as Stat) }}</StatusBadge>
              <template v-else>-</template>
            </template>
          </DataTable>
          <FormActions>
            <Button variant="outline" :disabled="matrixBusy" @click="loadMatrix(true)"><RefreshCw aria-hidden="true" />{{ t('vps.common.refresh') }}</Button>
            <Button @click="openPush"><Send aria-hidden="true" />{{ t('vps.latency.push') }}</Button>
          </FormActions>
        </PageSection>

        <PageSection v-if="hasResults" :cols="4" :title="t('vps.latency.relay')" :description="t('vps.latency.relayNote')">
          <FormField v-slot="field" :span="6" :label="t('vps.latency.from')">
            <SelectMenu :id="field.id" v-model="from" :label="t('vps.latency.from')" :options="fromOptions" />
          </FormField>
          <FormField v-slot="field" :span="6" :label="t('vps.latency.to')">
            <SelectMenu :id="field.id" v-model="to" :label="t('vps.latency.to')" :options="toOptions" />
          </FormField>
          <DataTable :columns="routeColumns" :rows="routes" row-key="key" :caption="t('vps.latency.relay')" :empty="t('vps.latency.noRoutes')">
            <template #cell-label="{ row }">
              <InlineGroup>
                {{ row.label }}
                <StatusBadge v-if="row.best" tone="success">{{ t('vps.latency.recommended') }}</StatusBadge>
              </InlineGroup>
            </template>
            <template #cell-rtt="{ row }">{{ formatMs(Number(row.rtt)) }}</template>
            <template #cell-jitter="{ row }">{{ formatMs(Number(row.jitter)) }}</template>
            <template #cell-loss="{ row }">{{ formatLoss(Number(row.loss)) }}</template>
            <template #cell-score="{ row }">{{ formatMs(Number(row.score)) }}</template>
          </DataTable>
          <p class="text-sm text-muted-foreground">
            {{ t('vps.latency.scoreHelp') }}
            <InfoTip :label="t('vps.latency.score')" :text="t('vps.latency.scoreTip')" />
          </p>
        </PageSection>
      </template>
    </template>

    <AppDialog v-model:open="detailOpen" :title="detailTarget?.name ?? ''" :description="detailTarget?.address">
      <LoadingState v-if="!detail" />
      <p v-else-if="!slots.length" class="text-sm text-muted-foreground">{{ t('vps.latency.detailEmpty') }}</p>
      <template v-else>
        <TrendChart v-if="slots.length > 1" :label="t('vps.latency.detailDay')" :labels="slotLabels" :series="latencySeries" :format="formatMs" />
        <TrendChart v-if="slots.length > 1" :label="t('vps.latency.detailLoss')" type="bar" :labels="slotLabels" :series="lossSeries" :format="formatLoss" />
        <TrendChart v-if="hours.length > 1" :label="t('vps.latency.detailHours')" type="bar" :labels="hourLabels" :series="hourSeries" :format="formatMs" />
      </template>
    </AppDialog>

    <AppDialog v-model:open="formOpen" :title="form.id ? t('vps.latency.edit') : t('vps.latency.add')">
      <FormField v-slot="field" :label="t('vps.latency.name')" :error="formInvalid('name')">
        <Input :id="field.id" v-model.trim="form.name" maxlength="40" autocomplete="off" :aria-invalid="field.invalid" :aria-describedby="field.describedby" />
      </FormField>
      <FormField v-slot="field" :label="t('vps.latency.address')" :help="t('vps.latency.addressHelp')" :error="formInvalid('address')">
        <Input :id="field.id" v-model.trim="form.address" spellcheck="false" autocomplete="off" :aria-invalid="field.invalid" :aria-describedby="field.describedby" />
      </FormField>
      <AlertBanner v-if="formAlert" tone="destructive">{{ formAlert }}</AlertBanner>
      <template #footer>
        <Button variant="outline" type="button" @click="formOpen = false">{{ t('component.cancel') }}</Button>
        <Button type="button" :disabled="busy || !form.name || !form.address" @click="saveForm">
          <Plus v-if="!form.id" aria-hidden="true" />{{ form.id ? t('vps.common.save') : t('vps.latency.add') }}
        </Button>
      </template>
    </AppDialog>

    <ConfirmDialog
      :open="removing !== null"
      :title="t('vps.latency.remove')"
      :description="t('vps.latency.removeConfirm', { name: removing?.name ?? '' })"
      :confirm-label="t('vps.latency.remove')"
      danger
      @confirm="remove"
      @update:open="(open: boolean) => { if (!open) clearLater(() => (removing = null)) }"
    />

    <AppDialog v-model:open="clashImportOpen" :title="t('vps.latency.clash.import')" :description="t('vps.latency.clash.importHelp')">
      <FileUpload v-model="clashFiles" accept=".yaml,.yml,.txt" :max-size="2097152" :label="t('vps.latency.clash.file')" />
      <FormField v-slot="field" :label="t('vps.latency.clash.text')" :help="t('vps.latency.clash.textHelp')" :error="clashInvalid">
        <Textarea :id="field.id" v-model="clashText" rows="8" spellcheck="false" autocapitalize="none" class="font-mono" :aria-invalid="field.invalid" :aria-describedby="field.describedby" />
      </FormField>
      <AlertBanner v-if="clashAlert" tone="destructive">{{ clashAlert }}</AlertBanner>
      <template #footer>
        <Button variant="outline" type="button" @click="clashImportOpen = false">{{ t('component.cancel') }}</Button>
        <Button type="button" :disabled="busy || !clashText.trim() || clashTooLong" @click="runClashImport"><Upload aria-hidden="true" />{{ t('vps.latency.clash.import') }}</Button>
      </template>
    </AppDialog>

    <AppDialog v-model:open="urlOpen" :title="t('vps.latency.clash.testUrl')">
      <FormField v-slot="field" :label="t('vps.latency.clash.testUrl')" :help="t('vps.latency.clash.testUrlHelp')" :error="urlInvalid">
        <Input :id="field.id" v-model.trim="testUrl" spellcheck="false" autocomplete="off" :aria-invalid="field.invalid" :aria-describedby="field.describedby" />
      </FormField>
      <AlertBanner v-if="urlAlert" tone="destructive">{{ urlAlert }}</AlertBanner>
      <template #footer>
        <Button variant="outline" type="button" @click="urlOpen = false">{{ t('component.cancel') }}</Button>
        <Button type="button" :disabled="busy || !testUrl" @click="saveUrl">{{ t('vps.common.save') }}</Button>
      </template>
    </AppDialog>

    <ConfirmDialog
      :open="removingNode !== null"
      :title="t('vps.latency.remove')"
      :description="t('vps.latency.clash.removeConfirm', { name: removingNode?.name ?? '' })"
      :confirm-label="t('vps.latency.remove')"
      danger
      @confirm="removeClash(false)"
      @update:open="(open: boolean) => { if (!open) clearLater(() => (removingNode = null)) }"
    />

    <ConfirmDialog
      :open="clearing"
      :title="t('vps.latency.clash.clear')"
      :description="t('vps.latency.clash.clearConfirm')"
      :confirm-label="t('vps.latency.clash.clear')"
      danger
      @confirm="removeClash(true)"
      @update:open="(open: boolean) => { if (!open) clearing = false }"
    />

    <AppDialog v-model:open="importOpen" :title="t('vps.latency.import')" :description="t('vps.latency.importHelp')">
      <p v-if="!fleetHosts.length" class="text-sm text-muted-foreground">{{ t('vps.latency.fleetEmpty') }}</p>
      <CheckboxField v-for="host in fleetHosts" :key="host.id" v-model="picked[host.id]" :label="host.name" :description="host.address" />
      <template #footer>
        <Button variant="outline" type="button" @click="importOpen = false">{{ t('component.cancel') }}</Button>
        <Button type="button" :disabled="busy || !pickedIds.length" @click="runImport"><Download aria-hidden="true" />{{ t('vps.latency.import') }}</Button>
      </template>
    </AppDialog>

    <AppDialog v-model:open="pushOpen" :title="t('vps.latency.push')" :description="t('vps.latency.pushHelp')">
      <p v-if="!fleetHosts.length" class="text-sm text-muted-foreground">{{ t('vps.latency.fleetEmpty') }}</p>
      <template v-else>
        <AlertBanner v-if="fleetHosts.some((host) => host.private)" tone="info">{{ t('vps.latency.pushPrivate') }}</AlertBanner>
        <CheckboxField v-for="host in fleetHosts" :key="host.id" v-model="picked[host.id]" :label="host.name" :description="host.address" />
      </template>
      <template #footer>
        <Button variant="outline" type="button" @click="pushOpen = false">{{ t('component.cancel') }}</Button>
        <Button type="button" :disabled="busy || !fleetHosts.length" @click="runPush"><Send aria-hidden="true" />{{ t('vps.latency.push') }}</Button>
      </template>
    </AppDialog>
  </CardGrid>
</template>
