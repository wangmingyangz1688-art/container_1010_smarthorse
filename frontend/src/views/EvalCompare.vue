<template>
  <div class="compare-page">
    <header class="compare-header">
      <div class="header-left">
        <h1>评测报告对比</h1>
        <p class="subtitle">
          选两份报告（改前基线 vs 改后变更），看<strong>逐 case 的变化</strong>和<strong>按 mode 的汇总</strong>。
          只读标量，不含 plan 与 trace。
        </p>
      </div>
      <div class="header-actions">
        <router-link class="ghost-btn" to="/eval_result">评测概览</router-link>
        <router-link class="ghost-btn" to="/">返回首页</router-link>
      </div>
    </header>

    <!-- 查看器未启用 -->
    <section v-if="capabilityChecked && !capabilityEnabled" class="panel notice">
      <h2>评测查看器未启用</h2>
      <p>后端 <code>EVAL_VIEWER_ENABLED=false</code>，在 <code>backend/.env</code> 打开后重启。</p>
    </section>

    <!-- 令牌闸门 -->
    <section v-else-if="tokenRequired && !token" class="panel notice">
      <h2>需要访问令牌</h2>
      <form class="token-form" @submit.prevent="unlock">
        <input
          v-model="tokenDraft"
          type="text"
          class="token-input"
          autocomplete="off"
          spellcheck="false"
          placeholder="EVAL_VIEWER_TOKEN"
          aria-label="评测查看器令牌"
        />
        <button type="submit" class="primary-btn" :disabled="loading">进入</button>
      </form>
    </section>

    <!-- 主界面 -->
    <template v-else>
      <section class="panel controls">
        <div class="control-row">
          <label class="control">
            <span class="k">基线（改前）</span>
            <select v-model="baselineName" :disabled="loading">
              <option v-for="r in reports" :key="r.name" :value="r.name">{{ r.name }}</option>
            </select>
          </label>
          <span class="arrow">→</span>
          <label class="control">
            <span class="k">变更（改后）</span>
            <select v-model="changeName" :disabled="loading">
              <option v-for="r in reports" :key="r.name" :value="r.name">{{ r.name }}</option>
            </select>
          </label>
          <button class="primary-btn" :disabled="loading || !baselineName || !changeName" @click="runDiff">
            {{ loading ? '对比中…' : '对比' }}
          </button>
        </div>
        <p v-if="errorMessage" class="error">{{ errorMessage }}</p>
      </section>

      <template v-if="diff">
        <!-- 元信息 -->
        <section class="panel meta-panel">
          <div><span class="k">基线</span> {{ baselineName }} · {{ diff.baseline.run_count }} 次运行</div>
          <div><span class="k">变更</span> {{ changeName }} · {{ diff.change.run_count }} 次运行</div>
          <div v-if="diff.baseline.suite_id !== diff.change.suite_id" class="warn">
            ⚠️ 两份报告的 suite_id 不一致（{{ diff.baseline.suite_id }} vs {{ diff.change.suite_id }}）
          </div>
        </section>

        <!-- 汇总 -->
        <section class="panel">
          <h2>按 mode 汇总</h2>
          <div v-for="mode in modes" :key="mode" class="agg-block">
            <h3>{{ mode }}</h3>
            <table class="agg-table">
              <thead>
                <tr><th>指标</th><th class="num">基线</th><th class="num">变更</th><th class="num">变化</th></tr>
              </thead>
              <tbody>
                <tr v-for="row in aggregateOf(mode)" :key="row.metric">
                  <td>{{ metricLabel(row.metric) }}</td>
                  <td class="num">{{ fmtVal(row.metric, row.baseline) }}</td>
                  <td class="num">{{ fmtVal(row.metric, row.change) }}</td>
                  <td class="num" :class="deltaTone(row)">{{ fmtDelta(row) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 逐 case -->
        <section class="panel">
          <h2>逐 case 变化（{{ diff.changed_case_count }} 个）</h2>
          <p v-if="!diff.per_case.length" class="muted">无变化。</p>
          <table v-else class="percase-table">
            <thead>
              <tr><th>case</th><th>mode</th><th>变化</th></tr>
            </thead>
            <tbody>
              <tr v-for="pc in diff.per_case" :key="pc.case_id + pc.mode">
                <td class="mono">{{ pc.case_id }}</td>
                <td>{{ pc.mode }}</td>
                <td>
                  <div v-for="c in pc.changes" :key="c.field" class="change-line">
                    <span class="field">{{ fieldLabel(c.field) }}</span>
                    <span class="mono">{{ formatChange(c) }}</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </section>
      </template>

      <section v-else-if="capabilityChecked" class="panel notice">
        <p class="muted">选择基线报告和变更报告后点「对比」。</p>
      </section>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  diffEvalReports,
  getEvalViewerCapability,
  listEvalReports,
} from '@/services/api'
import type {
  EvalDiffAggregateRow,
  EvalDiffChange,
  EvalDiffResult,
  EvalReportSummary,
} from '@/types'

const loading = ref(false)
const capabilityChecked = ref(false)
const capabilityEnabled = ref(false)
const tokenRequired = ref(false)
const reports = ref<EvalReportSummary[]>([])
const baselineName = ref('')
const changeName = ref('')
const diff = ref<EvalDiffResult | null>(null)
const errorMessage = ref('')

const token = ref('')
const tokenDraft = ref('')

const FIELD_LABELS: Record<string, string> = {
  status: '状态',
  acceptance_failures: '失败门',
  budget_score: '预算分',
  keyword_score: '关键词分',
  activity_type_score: '类型分',
  timeline_score: '时间轴分',
  grounding_score: '落地分',
  validator_score: '质检分',
  duration_ms: '耗时',
}

const METRIC_LABELS: Record<string, string> = {
  acceptance_rate: '验收率',
  budget_score_median: '预算分中位数',
  keyword_score_median: '关键词分中位数',
  activity_type_score_median: '类型分中位数',
  timeline_score_median: '时间轴分中位数',
  grounding_score_median: '落地分中位数',
  validator_score_median: '质检分中位数',
  budget_total_median: '花费金额中位数（参考）',
  duration_p50: '耗时 P50',
  duration_p95: '耗时 P95',
}

const modes = computed(() => Object.keys(diff.value?.aggregate || {}))

function fieldLabel(field: string): string {
  return FIELD_LABELS[field] || field
}

function metricLabel(metric: string): string {
  if (metric.startsWith('fail_')) return `失败门 ${metric.slice(5)}`
  return METRIC_LABELS[metric] || metric
}

function aggregateOf(mode: string): EvalDiffAggregateRow[] {
  return diff.value?.aggregate[mode] || []
}

function formatChange(c: EvalDiffChange): string {
  const b = fmtVal(c.field, c.baseline)
  const a = fmtVal(c.field, c.change)
  if (c.field === 'duration_ms' && typeof c.relative === 'number') {
    return `${b} → ${a}（${(c.relative * 100).toFixed(0)}%）`
  }
  return `${b} → ${a}`
}

function fmtVal(kind: string, value: unknown): string {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  if (kind === 'acceptance_rate') return `${(n * 100).toFixed(1)}%`
  if (kind === 'duration_ms' || kind === 'duration_p50' || kind === 'duration_p95') {
    return `${(n / 1000).toFixed(1)}s`
  }
  if (kind === 'budget_total_median') return `¥${n.toFixed(0)}`
  if (kind === 'acceptance_failures') {
    const list = value as string[]
    return list.length ? list.join(', ') : '（无）'
  }
  return String(value)
}

function deltaOf(row: EvalDiffAggregateRow): number | null {
  if (row.baseline === null || row.change === null) return null
  const b = Number(row.baseline)
  const c = Number(row.change)
  if (Number.isNaN(b) || Number.isNaN(c)) return null
  return c - b
}

function arrowChar(delta: number): string {
  if (delta > 1e-9) return '↑'
  if (delta < -1e-9) return '↓'
  return '—'
}

function fmtDelta(row: EvalDiffAggregateRow): string {
  const delta = deltaOf(row)
  if (delta === null) return ''
  if (row.metric === 'acceptance_rate') {
    return `${arrowChar(delta)} ${(delta * 100).toFixed(1)}pp`
  }
  if (row.metric === 'duration_p50' || row.metric === 'duration_p95') {
    return `${arrowChar(delta)} ${(delta / 1000).toFixed(1)}s`
  }
  if (row.metric === 'budget_total_median') {
    return `${arrowChar(delta)} ¥${delta.toFixed(0)}`
  }
  if (row.metric.startsWith('fail_')) {
    return `${arrowChar(delta)} ${delta > 0 ? '+' : ''}${delta.toFixed(0)}`
  }
  return `${arrowChar(delta)} ${delta > 0 ? '+' : ''}${delta.toFixed(1)}`
}

function deltaTone(row: EvalDiffAggregateRow): string {
  const delta = deltaOf(row)
  if (delta === null || Math.abs(delta) < 1e-9) return ''
  const up = delta > 0
  const m = row.metric
  if (m === 'acceptance_rate' || m.endsWith('_median')) {
    return up ? 'tone-ok' : 'tone-bad'
  }
  if (m.startsWith('fail_') || m.startsWith('duration_')) {
    return up ? 'tone-bad' : 'tone-ok'
  }
  return ''
}

async function loadReports(): Promise<void> {
  const payload = await listEvalReports(token.value)
  reports.value = payload.reports || []
  if (reports.value.length >= 2) {
    baselineName.value = reports.value[0].name
    changeName.value = reports.value[1].name
  } else if (reports.value.length === 1) {
    baselineName.value = reports.value[0].name
  }
}

async function runDiff(): Promise<void> {
  if (!baselineName.value || !changeName.value) return
  loading.value = true
  errorMessage.value = ''
  try {
    const payload = await diffEvalReports(
      token.value,
      baselineName.value,
      changeName.value,
      5
    )
    diff.value = payload.diff
  } catch (error: any) {
    diff.value = null
    errorMessage.value = `对比失败：${error?.message || error}`
  } finally {
    loading.value = false
  }
}

async function refreshAll(): Promise<void> {
  loading.value = true
  errorMessage.value = ''
  try {
    const capability = await getEvalViewerCapability()
    capabilityEnabled.value = capability.enabled
    tokenRequired.value = capability.token_required
    if (capability.enabled && (!capability.token_required || token.value)) {
      await loadReports()
    }
  } catch (error: any) {
    errorMessage.value = `无法读取查看器能力位：${error?.message || error}`
  } finally {
    capabilityChecked.value = true
    loading.value = false
  }
}

async function unlock(): Promise<void> {
  token.value = tokenDraft.value.trim()
  await refreshAll()
}

onMounted(() => {
  void refreshAll()
})
</script>

<style scoped>
.compare-page {
  max-width: 1100px;
  margin: 0 auto;
  padding: 24px 16px 64px;
  color: #1f2937;
}
.compare-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 20px;
}
.subtitle {
  color: #6b7280;
  margin: 6px 0 0;
}
.header-actions {
  display: flex;
  gap: 8px;
}
.panel {
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  padding: 18px 20px;
  margin-bottom: 16px;
}
.notice {
  background: #fffbeb;
  border-color: #fcd34d;
}
.controls .control-row {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}
.control {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.control select {
  min-width: 260px;
  padding: 8px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  font-size: 14px;
}
.arrow {
  padding-bottom: 8px;
  color: #9ca3af;
}
.k {
  font-size: 12px;
  color: #6b7280;
  font-weight: 600;
}
.error {
  color: #dc2626;
  margin-top: 8px;
}
.warn {
  color: #b45309;
  margin-top: 8px;
}
.muted {
  color: #9ca3af;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 13px;
}
.meta-panel div {
  margin: 4px 0;
}
.agg-block {
  margin-top: 12px;
}
.agg-block h3 {
  font-size: 15px;
  margin: 0 0 6px;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}
th,
td {
  text-align: left;
  padding: 7px 10px;
  border-bottom: 1px solid #f3f4f6;
}
th {
  color: #6b7280;
  font-weight: 600;
  font-size: 12px;
}
.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.change-line {
  padding: 2px 0;
}
.field {
  display: inline-block;
  min-width: 90px;
  color: #6b7280;
  font-size: 13px;
}
.tone-ok {
  color: #059669;
}
.tone-bad {
  color: #dc2626;
}
.primary-btn {
  padding: 9px 18px;
  background: #2563eb;
  color: #fff;
  border: none;
  border-radius: 6px;
  cursor: pointer;
  font-size: 14px;
}
.primary-btn:disabled {
  background: #93c5fd;
  cursor: not-allowed;
}
.ghost-btn {
  padding: 8px 14px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  color: #374151;
  text-decoration: none;
  font-size: 14px;
}
.token-form {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}
.token-input {
  flex: 1;
  max-width: 360px;
  padding: 8px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
}
</style>
