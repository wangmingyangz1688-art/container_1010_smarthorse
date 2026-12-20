<template>
  <div class="eval-page">
    <header class="eval-header">
      <div class="header-left">
        <h1>评测报告</h1>
        <p class="subtitle">
          选一份评测报告，先看清它属于<strong>哪种评测</strong>，再验了哪些指标、哪些指标其实拿不到数据。
          只读；报告已由后端投影，不含用户消息、POI 名称、地址与坐标。
        </p>
      </div>
      <div class="header-actions">
        <button class="ghost-btn" :disabled="loading" @click="refreshAll">
          {{ loading ? '加载中…' : '刷新' }}
        </button>
        <button v-if="token" class="ghost-btn" @click="clearToken">清除令牌</button>
        <router-link class="ghost-btn" to="/">返回首页</router-link>
      </div>
    </header>

    <!-- 查看器未启用：直接告诉用户要改哪个开关 -->
    <section v-if="capabilityChecked && !capabilityEnabled" class="panel notice">
      <h2>评测查看器未启用</h2>
      <p>
        后端当前 <code>EVAL_VIEWER_ENABLED=false</code>，数据接口按设计返回 404。
        在 <code>backend/.env</code> 中设置：
      </p>
      <pre>EVAL_VIEWER_ENABLED=true
# 可选：设置后必须携带 X-Eval-Viewer-Token
EVAL_VIEWER_TOKEN=</pre>
      <p class="muted">修改后需要重启后端进程（后端以 run_prod.py 启动，未开启 reload）。</p>
    </section>

    <!-- 令牌闸门：令牌只保存在页面内存，不写入 localStorage，也不进 URL -->
    <section v-else-if="tokenRequired && !token" class="panel notice">
      <h2>需要访问令牌</h2>
      <p>
        请求头 <code>X-Eval-Viewer-Token</code>。令牌只保存在本页面内存中，刷新即清除。
      </p>
      <form class="token-form" @submit.prevent="unlock">
        <input
          v-model="tokenDraft"
          type="text"
          class="token-input"
          autocomplete="off"
          autocapitalize="off"
          autocorrect="off"
          spellcheck="false"
          placeholder="EVAL_VIEWER_TOKEN"
          aria-label="评测查看器令牌"
        />
        <button type="submit" class="primary-btn" :disabled="loading">进入</button>
      </form>
      <p v-if="tokenDraft.length" class="muted token-hint">
        已输入 {{ tokenDraft.trim().length }} 个字符
      </p>
      <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
    </section>

    <template v-else>
      <p v-if="errorMessage" class="panel error-text">{{ errorMessage }}</p>

      <div class="eval-layout">
        <!-- 左侧：报告列表 -->
        <aside class="panel list-panel">
          <div class="panel-head">
            <h2>报告列表</h2>
            <span class="count">{{ reports.length }}</span>
          </div>
          <p class="dir-hint mono">{{ reportsDir || '—' }}</p>
          <p v-if="capabilityChecked && !reportsDirExists" class="warn-text">
            报告目录不存在。先跑一次评测：
            <code>python run_evals.py --profile smoke --mode all</code>
          </p>
          <p v-else-if="!reports.length" class="muted empty">
            目录下没有 <code>.json</code> 报告。
          </p>
          <ul class="report-list">
            <li
              v-for="rep in reports"
              :key="rep.name"
              class="report-item"
              :class="{ active: rep.name === selectedName }"
              @click="selectReport(rep.name)"
            >
              <div class="row1">
                <span class="kind-badge" :class="kindTone(rep.kind)">{{ rep.kind_label }}</span>
                <span v-if="rep.profile" class="profile-tag">{{ rep.profile }}</span>
              </div>
              <div class="row2 mono name">{{ rep.name }}</div>
              <div class="row3">
                {{ rep.case_count }} 用例 × {{ rep.modes.length }} 模式
                · {{ rep.run_count }} 次
                · {{ formatClock(rep.generated_at || '') }}
              </div>
              <div class="row3">
                <span v-for="m in rep.modes" :key="m" class="mini-rate">
                  {{ m }}
                  <b :class="rateTone(rep.acceptance[m]?.acceptance_rate)">
                    {{ pct(rep.acceptance[m]?.acceptance_rate) }}
                  </b>
                </span>
              </div>
            </li>
          </ul>
        </aside>

        <!-- 右侧：报告详情 -->
        <main class="detail">
          <div v-if="loadingDetail" class="panel muted">加载报告中…</div>
          <div v-else-if="!detail" class="panel muted">从左侧选择一份报告。</div>

          <template v-else>
            <!-- 这是什么类型的评测 -->
            <section class="panel type-card">
              <div class="type-head">
                <span class="kind-badge lg" :class="kindTone(detail.report.kind)">
                  {{ detail.report.kind_label }}
                </span>
                <code class="kind-code">{{ detail.report.kind }}</code>
              </div>
              <p class="type-desc">{{ detail.report.kind_description }}</p>
              <div class="fact-grid">
                <div class="fact">
                  <span class="fk">suite</span>
                  <span class="fv mono">{{ detail.report.suite_id || '—' }}</span>
                </div>
                <div class="fact">
                  <span class="fk">profile</span>
                  <span class="fv">
                    {{ detail.report.profile || '—' }}
                    <em v-if="detail.report.profile_derived">（按用例标签推导）</em>
                  </span>
                </div>
                <div class="fact">
                  <span class="fk">模式</span>
                  <span class="fv">{{ detail.report.modes.join(' / ') || '—' }}</span>
                </div>
                <div class="fact">
                  <span class="fk">用例 / 运行</span>
                  <span class="fv">{{ detail.report.case_count }} / {{ detail.report.run_count }}</span>
                </div>
                <div class="fact">
                  <span class="fk">重复次数</span>
                  <span class="fv">{{ detail.report.repetitions ?? '—' }}</span>
                </div>
                <div class="fact">
                  <span class="fk">外部变量</span>
                  <span class="fv">
                    {{ detail.report.is_reproducible_externals ? '已冻结（固定回放）' : '未冻结（真实供应商）' }}
                  </span>
                </div>
                <div class="fact">
                  <span class="fk">稳定性可评估</span>
                  <span class="fv">{{ stabilityLabel }}</span>
                </div>
                <div class="fact">
                  <span class="fk">大小 / 生成时间</span>
                  <span class="fv">
                    {{ sizeKb(detail.report.size_bytes) }} ·
                    {{ formatClock(detail.report.generated_at || '') }}
                  </span>
                </div>
              </div>
              <p v-if="detail.report.stability_assessable === false" class="muted tip">
                本次重复次数不足 2，稳定性分级全部落到
                <code>INSUFFICIENT_REPETITIONS</code>——这是<strong>数据不足</strong>，不是"方案不稳定"。
              </p>
            </section>

            <!-- 概览数字 -->
            <div class="cards">
              <div v-for="m in detail.report.modes" :key="m" class="card">
                <div class="ck">{{ m }} · 验收通过率</div>
                <div class="cv" :class="rateTone(aggAcceptance(m))">{{ pct(aggAcceptance(m)) }}</div>
                <div class="cn">
                  {{ aggRunCount(m) }} 次运行 ·
                  P50 {{ ms(aggOf(m).p50_latency_ms) }} ·
                  P95 {{ ms(aggOf(m).p95_latency_ms) }}
                </div>
              </div>
              <div class="card">
                <div class="ck">失败运行</div>
                <div class="cv" :class="failedRuns.length ? 'tone-bad' : 'tone-ok'">
                  {{ failedRuns.length }}
                </div>
                <div class="cn">共 {{ detail.data.results.length }} 次运行</div>
              </div>
            </div>

            <!-- 通过矩阵 -->
            <section class="panel">
              <div class="panel-head">
                <h2>通过矩阵</h2>
                <div class="filters">
                  <button
                    v-for="f in filterOptions"
                    :key="f.value"
                    :class="{ on: matrixFilter === f.value }"
                    @click="matrixFilter = f.value"
                  >
                    {{ f.label }}
                  </button>
                </div>
              </div>
              <p class="legend">
                <span><i class="sw ok"></i>✓ 通过</span>
                <span><i class="sw bad"></i>✗ 未通过（计入验收）</span>
                <span><i class="sw waived"></i>△ 已豁免（本用例未声明该门）</span>
                <span><i class="sw none"></i>– 未要求</span>
                <span class="muted">
                  行 = 用例 × 模式，列 = 7 道验收门（按判定顺序）；悬停任一格可看该门的原因码。
                  <b>timeline 与 validator 是可选门</b>：用例未声明 <code>require_*</code> 时不计入验收，
                  所以"✗ 但整行验收通过"是正确行为，不是矛盾。
                </span>
              </p>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>case</th>
                      <th>模式</th>
                      <th v-for="g in GATE_DEFS" :key="g.key" class="cell">{{ g.label }}</th>
                      <th>状态</th>
                      <th>验收</th>
                      <th class="num">耗时</th>
                      <th>失败门</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(run, idx) in matrixRows" :key="idx">
                      <td><code>{{ run.case_id || '—' }}</code></td>
                      <td>{{ run.mode || '—' }}</td>
                      <td
                        v-for="g in GATE_DEFS"
                        :key="g.key"
                        class="cell"
                        :class="gateCell(run, g.key).state"
                        :title="gateCell(run, g.key).hint"
                      >
                        {{ gateCell(run, g.key).text }}
                      </td>
                      <td>{{ run.status || '—' }}</td>
                      <td>
                        <span class="pill" :class="run.metrics.acceptance_passed ? 'tone-ok' : 'tone-bad'">
                          {{ run.metrics.acceptance_passed ? '通过' : '未通过' }}
                        </span>
                      </td>
                      <td class="num">{{ ms(run.duration_ms) }}</td>
                      <td class="muted">
                        {{ (run.metrics.acceptance_failures || []).join(', ') || '—' }}
                      </td>
                    </tr>
                    <tr v-if="!matrixRows.length">
                      <td :colspan="GATE_DEFS.length + 6" class="muted">当前筛选下没有运行记录。</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>

            <!-- 指标通过率 -->
            <section class="panel">
              <div class="panel-head"><h2>指标通过率</h2></div>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>指标</th>
                      <th v-for="m in detail.report.modes" :key="m" class="num">{{ m }}</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="row in metricRows" :key="row.key">
                      <td>
                        {{ row.label }}
                        <span class="muted"><code>{{ row.key }}</code></span>
                      </td>
                      <td v-for="m in detail.report.modes" :key="m" class="num">
                        <span class="pill" :class="ratePill(aggOf(m)[row.key])">
                          {{ pct(aggOf(m)[row.key]) }}
                        </span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>

            <!-- 失败原因 -->
            <section class="panel">
              <div class="panel-head"><h2>验收失败原因</h2></div>
              <p v-if="!failureRows.length" class="muted">本次没有验收失败。</p>
              <div v-else class="table-wrap">
                <table>
                  <thead>
                    <tr><th>模式</th><th>失败门</th><th class="num">次数</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="(row, idx) in failureRows" :key="idx">
                      <td>{{ row.mode }}</td>
                      <td><code>{{ row.reason }}</code></td>
                      <td class="num">{{ row.count }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>

            <!-- 拿不到值的指标 -->
            <section class="panel warn-panel">
              <div class="panel-head"><h2>取不到值的指标（不要当成 0）</h2></div>
              <p class="warn-text">
                下列字段"存在"但恒为空或恒为 0，含义是<strong>采集不到</strong>，不是"表现良好"。
              </p>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr><th>字段</th><th>含义</th><th>本次实测值</th><th>为什么</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="row in nullRows" :key="row.key">
                      <td><code>{{ row.key }}</code></td>
                      <td>{{ row.label }}</td>
                      <td><span class="pill tone-na">{{ row.value }}</span></td>
                      <td class="muted">{{ row.why }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>

            <!-- 约束影子 -->
            <section class="panel">
              <div class="panel-head"><h2>约束影子（诊断旁路，不影响验收）</h2></div>
              <div v-for="m in detail.report.modes" :key="m" class="shadow-block">
                <h3>{{ m }}</h3>
                <div class="table-wrap">
                  <table>
                    <tbody>
                      <tr v-for="row in shadowRows(m)" :key="row.label">
                        <td class="shadow-label">{{ row.label }}</td>
                        <td>
                          <template v-if="row.codes.length">
                            <div v-for="code in row.codes" :key="code.text">
                              <code>{{ code.text }}</code> ×{{ code.count }}
                            </div>
                          </template>
                          <template v-else>{{ row.text }}</template>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
              <p class="muted tip">
                影子不参与验收、不影响生产选点。「选择匹配率」要求影子与生产选点的有序元组
                <strong>完全一致</strong>才计 1，而生产侧会收进所有带 <code>poi_id</code> 的节点，
                因此该指标<strong>结构性偏低</strong>——低不等于影子更差。
              </p>
            </section>

            <!-- 逐次运行明细 -->
            <section class="panel">
              <div class="panel-head">
                <h2>逐次运行明细</h2>
                <span class="count">{{ detail.data.results.length }}</span>
              </div>
              <details v-for="(run, idx) in detail.data.results" :key="idx" class="run-detail">
                <summary>
                  <code>{{ run.case_id }}</code>
                  <span class="mode-tag">{{ run.mode }}</span>
                  <span class="pill" :class="run.metrics.acceptance_passed ? 'tone-ok' : 'tone-bad'">
                    {{ run.metrics.acceptance_passed ? '通过' : '未通过' }}
                  </span>
                  <span class="muted">{{ ms(run.duration_ms) }}</span>
                </summary>
                <div class="kv">
                  <div>tags</div><div>{{ (run.case_tags || []).join(', ') || '—' }}</div>
                  <div>运行状态</div><div>{{ run.status || '—' }}</div>
                  <div>失败门</div>
                  <div>{{ (run.metrics.acceptance_failures || []).join(', ') || '无' }}</div>
                  <div>关键词命中</div><div>{{ kvText(run.metrics.keyword_hits) }}</div>
                  <div>活动类型</div><div>{{ kvText(run.metrics.activity_type_hits) }}</div>
                  <div>预算 / 落地率</div>
                  <div>{{ run.metrics.budget_total ?? '—' }} / {{ pct(run.metrics.grounded_poi_ratio) }}</div>
                  <div>Validator 分</div><div>{{ run.metrics.validator_score ?? '—' }}</div>
                  <div>节点 / LLM 调用</div>
                  <div>
                    {{ run.observability?.node?.call_count ?? '—' }} /
                    {{ run.observability?.llm?.call_count ?? '—' }}
                    （错误 {{ run.observability?.llm?.error_count ?? 0 }}）
                  </div>
                  <div>LLM 组件耗时</div><div>{{ llmComponentText(run) }}</div>
                  <div>固定回放</div>
                  <div>
                    {{ run.replay?.fixture_id || '—' }}
                    （未命中 {{ run.replay?.miss_count ?? 0 }}，
                    丢弃记忆写入 {{ run.replay?.discarded_memory_writes ?? '—' }}）
                  </div>
                </div>
              </details>
            </section>

            <!-- 报告自述局限 -->
            <section v-if="detail.data.limitations.length" class="panel">
              <div class="panel-head"><h2>报告自述的局限</h2></div>
              <ul class="limits">
                <li v-for="(item, idx) in detail.data.limitations" :key="idx">{{ item }}</li>
              </ul>
            </section>

            <!-- 按 tag 切片 -->
            <section v-if="tagSliceRows.length" class="panel">
              <div class="panel-head"><h2>按 tag 切片</h2></div>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>模式</th><th>tag</th><th class="num">运行</th>
                      <th class="num">success</th><th class="num">验收</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(row, idx) in tagSliceRows" :key="idx">
                      <td>{{ row.mode }}</td>
                      <td><code>{{ row.tag }}</code></td>
                      <td class="num">{{ row.runCount }}</td>
                      <td class="num">{{ pct(row.successRate) }}</td>
                      <td class="num">
                        <span class="pill" :class="ratePill(row.acceptanceRate)">
                          {{ pct(row.acceptanceRate) }}
                        </span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>
          </template>
        </main>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 评测报告查看器（只读）。
 *
 * 与 TraceViewer 的关系：同构的"闸门 → 列表 → 详情"交互，但回答的问题不同——
 * Trace 回答"这一次运行做了什么"，本页回答"这一批评测是什么类型、验了什么、测不到什么"。
 *
 * 报告已由后端投影（丢弃 plan 与 trace），因此本页不含任何地点身份或用户原文；
 * 需要看某次运行内部细节时，请用 /trace 配合 run_id。
 */
import { computed, onMounted, ref } from 'vue'
import {
  getEvalReport,
  getEvalViewerCapability,
  listEvalReports,
} from '@/services/api'
import type {
  EvalReportDetailResponse,
  EvalReportSummary,
  EvalRun,
  EvalRunMetrics,
} from '@/types'

/** 7 道验收门，按判定顺序 */
const GATE_DEFS = [
  { key: 'expected_status_passed', label: '期望状态' },
  { key: 'keywords', label: '关键词' },
  { key: 'activity_types', label: '活动类型' },
  { key: 'budget_passed', label: '预算' },
  { key: 'grounding_passed', label: 'POI落地' },
  { key: 'timeline_feasible', label: '时间轴' },
  { key: 'validator_passed', label: 'Validator' },
] as const

const METRIC_ROWS = [
  { key: 'expected_status_rate', label: '期望状态' },
  { key: 'hard_constraint_rate', label: '硬约束' },
  { key: 'budget_pass_rate', label: '预算' },
  { key: 'grounding_pass_rate', label: 'POI 落地' },
  { key: 'timeline_feasible_rate', label: '时间轴' },
  { key: 'validator_pass_rate', label: 'Validator' },
  { key: 'acceptance_rate', label: '总验收' },
] as const

const SHADOW_CODE_LABELS: Array<[string, string]> = [
  ['policy_version_counts', '策略版本'],
  ['violation_code_counts', '约束违反'],
  ['mapping_issue_code_counts', '映射问题'],
  ['selection_comparison_code_counts', '选择比较'],
  ['catalog_attribution_code_counts', '目录归因'],
  ['category_comparison_code_counts', '类别比较'],
  ['reason_code_counts', '原因码'],
]

const loading = ref(false)
const loadingDetail = ref(false)
const capabilityChecked = ref(false)
const capabilityEnabled = ref(false)
const tokenRequired = ref(false)
const reportsDirExists = ref(true)
const reportsDir = ref('')
const reports = ref<EvalReportSummary[]>([])
const selectedName = ref('')
const detail = ref<EvalReportDetailResponse | null>(null)
const errorMessage = ref('')
const matrixFilter = ref<'all' | 'fast' | 'agent' | 'fail'>('all')

/** 令牌只存在页面内存里：不写 localStorage，不进 URL，刷新即失效 */
const token = ref('')
const tokenDraft = ref('')

const filterOptions = [
  { value: 'all', label: '全部' },
  { value: 'fast', label: 'fast' },
  { value: 'agent', label: 'agent' },
  { value: 'fail', label: '只看未通过' },
] as const

// ---------------------------------------------------------------------------
// 展示辅助
// ---------------------------------------------------------------------------

function pct(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${(value * 100).toFixed(1)}%`
}

function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${(value / 1000).toFixed(1)}s`
}

function sizeKb(bytes: number | null | undefined): string {
  if (!bytes) return '—'
  return `${(bytes / 1024).toFixed(0)} KB`
}

function formatClock(iso: string): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getMonth() + 1}/${date.getDate()} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function allTrue(map: Record<string, boolean> | undefined): boolean | null {
  if (!map) return null
  const values = Object.values(map)
  if (!values.length) return null
  return values.every(Boolean)
}

/** 本页的门名 → 后端 acceptance_failures 使用的原因码（metrics.ACCEPTANCE_FAILURE_ORDER） */
const GATE_FAILURE_KEY: Record<string, string> = {
  expected_status_passed: 'expected_status',
  keywords: 'required_keywords',
  activity_types: 'required_activity_types',
  budget_passed: 'budget_limit',
  grounding_passed: 'grounded_poi_ratio',
  timeline_feasible: 'timeline_feasibility',
  validator_passed: 'validator',
}

/**
 * 门的"原始计算结果"。它**不等于验收结论**：
 * metrics.py 里 timeline_feasibility 与 validator 是可选门，用例没声明
 * require_timeline_feasible / require_validator_pass 时会被算作 True（豁免）；
 * 关键词与活动类型为空集时 all([]) 也天然为真。
 */
function gateValue(run: EvalRun, key: string): boolean | null {
  const metrics = run.metrics as EvalRunMetrics
  if (key === 'keywords') return allTrue(metrics.keyword_hits)
  if (key === 'activity_types') return allTrue(metrics.activity_type_hits)
  const raw = (metrics as unknown as Record<string, unknown>)[key]
  return typeof raw === 'boolean' ? raw : null
}

/**
 * 四种状态必须分开显示，否则"✗ 但验收通过"看起来像自相矛盾：
 * - ok     有要求且满足
 * - fail   出现在 acceptance_failures 里，真正拉低验收
 * - waived 原始计算为假，但本用例未声明该门要求 → 不计入验收
 * - none   本用例未要求这一项（空集天然为真）
 */
function gateCell(
  run: EvalRun,
  key: string
): { state: string; text: string; hint: string } {
  const failureKey = GATE_FAILURE_KEY[key] || key
  const failed = (run.metrics.acceptance_failures || []).includes(failureKey)
  if (failed) {
    return { state: 'g-bad', text: '✗', hint: `${failureKey}：未通过，已计入验收失败` }
  }
  const raw = gateValue(run, key)
  if (raw === false) {
    return {
      state: 'g-waived',
      text: '△',
      hint: `${failureKey}：原始计算未通过，但本用例未声明该门要求，已豁免、不计入验收`,
    }
  }
  if (raw === null) {
    return {
      state: 'g-none',
      text: '–',
      hint: `${failureKey}：本用例未要求这一项，验收时天然视为满足`,
    }
  }
  return { state: 'g-ok', text: '✓', hint: `${failureKey}：通过` }
}

function kindTone(kind: string): string {
  if (kind === 'offline_replay_eval') return 'tone-info'
  if (kind === 'route_quality_experiment') return 'tone-warn'
  return 'tone-na'
}

function rateTone(value: number | null | undefined): string {
  if (value === null || value === undefined) return 'tone-na'
  if (value >= 0.999) return 'tone-ok'
  if (value <= 0.5) return 'tone-bad'
  return 'tone-warn'
}

function ratePill(value: number | null | undefined): string {
  return rateTone(value)
}

function kvText(map: Record<string, boolean> | undefined): string {
  const entries = Object.entries(map || {})
  if (!entries.length) return '—'
  return entries.map(([key, ok]) => `${key}${ok ? '✓' : '✗'}`).join('  ')
}

function llmComponentText(run: EvalRun): string {
  const components = run.observability?.llm?.components || {}
  const entries = Object.entries(components)
  if (!entries.length) return '—'
  return entries
    .sort((a, b) => (b[1].duration_ms || 0) - (a[1].duration_ms || 0))
    .map(([name, info]) => `${name} ${ms(info.duration_ms)}`)
    .join('　')
}

// ---------------------------------------------------------------------------
// 派生数据
// ---------------------------------------------------------------------------

const stabilityLabel = computed(() => {
  const value = detail.value?.report.stability_assessable
  if (value === null || value === undefined) return '—'
  return value ? '是' : '否（重复次数 < 2）'
})

function aggOf(mode: string): Record<string, any> {
  return (detail.value?.data.aggregates?.[mode] || {}) as Record<string, any>
}

function aggAcceptance(mode: string): number | null {
  const value = aggOf(mode).acceptance_rate
  return typeof value === 'number' ? value : null
}

function aggRunCount(mode: string): number | string {
  const value = aggOf(mode).run_count
  return typeof value === 'number' ? value : '—'
}

const matrixRows = computed<EvalRun[]>(() => {
  const runs = detail.value?.data.results || []
  const order = ['fast', 'agent']
  const sorted = [...runs].sort((a, b) => {
    const byCase = String(a.case_id).localeCompare(String(b.case_id))
    if (byCase !== 0) return byCase
    return order.indexOf(String(a.mode)) - order.indexOf(String(b.mode))
  })
  if (matrixFilter.value === 'all') return sorted
  if (matrixFilter.value === 'fail') return sorted.filter((r) => !r.metrics.acceptance_passed)
  return sorted.filter((r) => r.mode === matrixFilter.value)
})

const failedRuns = computed(() =>
  (detail.value?.data.results || []).filter((r) => !r.metrics.acceptance_passed)
)

const metricRows = METRIC_ROWS

const failureRows = computed(() => {
  const rows: Array<{ mode: string; reason: string; count: number }> = []
  const aggregates = detail.value?.data.aggregates || {}
  for (const [mode, agg] of Object.entries(aggregates)) {
    const counts = (agg as Record<string, any>).acceptance_failure_counts || {}
    for (const [reason, count] of Object.entries(counts)) {
      const numeric = typeof count === 'number' ? count : 0
      if (numeric > 0) rows.push({ mode, reason, count: numeric })
    }
  }
  return rows
})

const nullRows = computed(() => {
  const runs = detail.value?.data.results || []
  const sample = runs[0]
  const retries = aggOf(detail.value?.report.modes[0] || 'fast').observability?.observed_retry_count
  const show = (value: unknown) =>
    value === null || value === undefined ? 'null' : String(value)
  return [
    {
      key: 'token_count',
      label: 'token 用量',
      value: show(sample?.metrics.token_count),
      why: 'LLM 客户端不上报 usage，恒为 null',
    },
    {
      key: 'estimated_cost',
      label: '成本估算',
      value: show(sample?.metrics.estimated_cost),
      why: '同上，恒为 null',
    },
    {
      key: 'observed_retry_count',
      label: '观测到的重试次数',
      value: show(retries),
      why: '工具层无重试循环，唯一写入源硬编码 0',
    },
    {
      key: 'usage_coverage',
      label: 'usage 覆盖率',
      value: show(sample?.observability?.llm?.usage_coverage),
      why: '恒为 0——不是"用量为零"，是"拿不到用量"',
    },
  ]
})

function shadowRows(mode: string): Array<{
  label: string
  text: string
  codes: Array<{ text: string; count: number }>
}> {
  const shadow = (aggOf(mode).constraint_shadow || {}) as Record<string, any>
  const rows = SHADOW_CODE_LABELS.filter(([key]) => {
    const value = shadow[key]
    return value && Object.keys(value).length > 0
  }).map(([key, label]) => ({
    label,
    text: '',
    codes: Object.entries(shadow[key] as Record<string, number>).map(([code, count]) => ({
      text: code,
      count,
    })),
  }))

  const scalars: Array<[string, string]> = [
    ['reported_count', '上报'],
    ['evaluated_count', '已评估'],
    ['skipped_count', '跳过'],
    ['failed_count', '失败'],
    ['feasible_count', '可行'],
    ['infeasible_count', '不可行'],
    ['comparable_count', '可比重'],
  ]
  const head = scalars
    .filter(([key]) => typeof shadow[key] === 'number')
    .map(([key, label]) => ({ label, text: String(shadow[key]), codes: [] }))
  const rates: Array<[string, string]> = [
    ['evaluation_rate', '评估率'],
    ['feasible_rate', '可行率'],
    ['selection_match_rate', '选择匹配率'],
  ]
  const tail = rates
    .filter(([key]) => typeof shadow[key] === 'number')
    .map(([key, label]) => ({ label, text: pct(shadow[key]), codes: [] }))
  return [...head, ...tail, ...rows]
}

const tagSliceRows = computed(() => {
  const rows: Array<{
    mode: string
    tag: string
    runCount: number
    successRate: number | null
    acceptanceRate: number | null
  }> = []
  const aggregates = detail.value?.data.aggregates || {}
  for (const [mode, agg] of Object.entries(aggregates)) {
    const slices = (agg as Record<string, any>).tag_slices || {}
    for (const [tag, slice] of Object.entries(slices)) {
      const item = slice as Record<string, any>
      rows.push({
        mode,
        tag,
        runCount: item.run_count ?? 0,
        successRate: item.success_rate ?? null,
        acceptanceRate: item.acceptance_rate ?? null,
      })
    }
  }
  // 验收率低的排前面，便于一眼看到薄弱场景
  return rows.sort((a, b) => {
    const av = a.acceptanceRate === null ? 2 : a.acceptanceRate
    const bv = b.acceptanceRate === null ? 2 : b.acceptanceRate
    if (av !== bv) return av - bv
    return a.tag.localeCompare(b.tag)
  })
})

// ---------------------------------------------------------------------------
// 数据加载
// ---------------------------------------------------------------------------

async function loadReports(): Promise<void> {
  const payload = await listEvalReports(token.value)
  reports.value = payload.reports || []
  reportsDirExists.value = payload.reports_dir_exists
  reportsDir.value = payload.reports_dir
  if (!selectedName.value && reports.value.length) {
    await selectReport(reports.value[0].name)
  }
}

async function selectReport(name: string): Promise<void> {
  selectedName.value = name
  loadingDetail.value = true
  errorMessage.value = ''
  try {
    detail.value = await getEvalReport(token.value, name)
    matrixFilter.value = 'all'
  } catch (error: any) {
    detail.value = null
    errorMessage.value = `读取报告失败：${error?.message || error}`
    if (error?.status === 403) {
      errorMessage.value += '（令牌无效，请清除后重新输入）'
    }
  } finally {
    loadingDetail.value = false
  }
}

async function refreshAll(): Promise<void> {
  loading.value = true
  errorMessage.value = ''
  try {
    const capability = await getEvalViewerCapability()
    capabilityEnabled.value = capability.enabled
    tokenRequired.value = capability.token_required
    reportsDirExists.value = capability.reports_dir_exists
    reportsDir.value = capability.reports_dir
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

function clearToken(): void {
  token.value = ''
  tokenDraft.value = ''
  reports.value = []
  detail.value = null
  selectedName.value = ''
  void refreshAll()
}

onMounted(() => {
  void refreshAll()
})
</script>

<style scoped>
.eval-page {
  min-height: 100vh;
  background: #f1f5f9;
  padding: 24px;
  color: #0f172a;
}

.eval-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.eval-header h1 {
  font-size: 22px;
  font-weight: 700;
}

.subtitle {
  color: #64748b;
  font-size: 13px;
  margin-top: 4px;
  max-width: 900px;
  line-height: 1.6;
}

.header-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.panel {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 16px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05);
  margin-bottom: 14px;
}

.notice h2 {
  font-size: 16px;
  margin-bottom: 8px;
}

.notice p {
  font-size: 13px;
  color: #475569;
  margin-bottom: 8px;
}

.notice pre {
  background: #0f172a;
  color: #e2e8f0;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
  overflow-x: auto;
}

.notice code,
.muted code,
.warn-text code {
  background: #f1f5f9;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}

.token-form {
  display: flex;
  gap: 8px;
  margin: 12px 0;
}

.token-form input {
  flex: 1;
  padding: 8px 12px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  font-size: 13px;
}

.token-form .token-input {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  letter-spacing: 0.02em;
}

.token-hint {
  margin: -4px 0 8px;
}

.primary-btn,
.ghost-btn {
  border-radius: 8px;
  font-size: 13px;
  padding: 8px 14px;
  cursor: pointer;
  border: 1px solid transparent;
  text-decoration: none;
  display: inline-flex;
  align-items: center;
}

.primary-btn {
  background: #2563eb;
  color: #fff;
}

.primary-btn:disabled,
.ghost-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.ghost-btn {
  background: #fff;
  border-color: #cbd5e1;
  color: #334155;
}

.eval-layout {
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

@media (max-width: 1080px) {
  .eval-layout {
    grid-template-columns: 1fr;
  }
}

.list-panel {
  position: sticky;
  top: 24px;
  max-height: calc(100vh - 48px);
  overflow: auto;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.panel-head h2 {
  font-size: 15px;
  font-weight: 700;
}

.count {
  background: #eef2f7;
  color: #475569;
  border-radius: 999px;
  padding: 1px 9px;
  font-size: 12px;
}

.dir-hint {
  font-size: 11px;
  color: #94a3b8;
  word-break: break-all;
  margin-bottom: 8px;
}

.report-list {
  list-style: none;
  padding: 0;
  margin: 0;
}

.report-item {
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  padding: 10px;
  margin-bottom: 8px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.report-item:hover {
  border-color: #93c5fd;
}

.report-item.active {
  border-color: #2563eb;
  background: #f8fafc;
}

.row1 {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-bottom: 4px;
  flex-wrap: wrap;
}

.row2.name {
  font-size: 12px;
  color: #0f172a;
  word-break: break-all;
  margin-bottom: 4px;
}

.row3 {
  font-size: 11.5px;
  color: #64748b;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.mini-rate b {
  font-weight: 700;
}

.kind-badge {
  border-radius: 999px;
  padding: 1px 9px;
  font-size: 11.5px;
  font-weight: 600;
}

.kind-badge.lg {
  font-size: 13px;
  padding: 3px 12px;
}

.profile-tag,
.mode-tag {
  background: #eef2f7;
  color: #475569;
  border-radius: 6px;
  padding: 1px 7px;
  font-size: 11px;
}

.tone-ok {
  background: #dcfce7;
  color: #15803d;
}

.tone-bad {
  background: #fee2e2;
  color: #b91c1c;
}

.tone-warn {
  background: #fef3c7;
  color: #b45309;
}

.tone-info {
  background: #dbeafe;
  color: #1d4ed8;
}

.tone-na {
  background: #eef2f7;
  color: #64748b;
}

.type-card .type-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}

.kind-code {
  background: #f1f5f9;
  color: #475569;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 12px;
}

.type-desc {
  font-size: 13px;
  color: #475569;
  line-height: 1.7;
  margin-bottom: 12px;
}

.fact-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 6px 18px;
}

.fact {
  display: flex;
  gap: 8px;
  font-size: 12.5px;
  border-bottom: 1px dashed #eef2f7;
  padding: 4px 0;
}

.fact .fk {
  color: #94a3b8;
  min-width: 96px;
}

.fact .fv {
  color: #0f172a;
  word-break: break-all;
}

.fact .fv em {
  color: #94a3b8;
  font-style: normal;
  font-size: 11.5px;
}

.tip {
  font-size: 12px;
  margin-top: 10px;
  line-height: 1.7;
}

.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin-bottom: 14px;
}

.card {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 14px 16px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05);
}

.card .ck {
  color: #64748b;
  font-size: 12px;
  margin-bottom: 6px;
}

.card .cv {
  font-size: 24px;
  font-weight: 700;
  border-radius: 8px;
}

.card .cn {
  color: #94a3b8;
  font-size: 11.5px;
  margin-top: 6px;
}

.filters {
  display: flex;
  gap: 6px;
}

.filters button {
  background: #fff;
  border: 1px solid #cbd5e1;
  color: #334155;
  border-radius: 7px;
  padding: 4px 12px;
  font-size: 12.5px;
  cursor: pointer;
}

.filters button.on {
  background: #2563eb;
  border-color: #2563eb;
  color: #fff;
}

.legend {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #64748b;
  margin-bottom: 10px;
  align-items: center;
}

.legend span {
  display: flex;
  align-items: center;
  gap: 5px;
}

.sw {
  width: 12px;
  height: 12px;
  border-radius: 3px;
  display: inline-block;
}

.sw.ok {
  background: #bbf7d0;
}

.sw.bad {
  background: #fecaca;
}

.sw.na {
  background: #e2e8f0;
}

.sw.waived {
  background: #fde68a;
}

.sw.none {
  background: #e2e8f0;
  border: 1px solid #cbd5e1;
}

.table-wrap {
  overflow-x: auto;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

th,
td {
  padding: 7px 9px;
  text-align: left;
  border-bottom: 1px solid #eef2f7;
}

th {
  background: #f8fafc;
  color: #64748b;
  font-weight: 600;
  font-size: 12px;
  white-space: nowrap;
}

td.num,
th.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.cell {
  width: 40px;
  text-align: center;
  font-weight: 700;
}

.g-ok {
  background: #dcfce7;
  color: #15803d;
}

.g-bad {
  background: #fee2e2;
  color: #b91c1c;
}

.g-na {
  background: #f8fafc;
  color: #94a3b8;
}

/* 已豁免：原始计算未通过，但用例未声明该门要求，不计入验收 */
.g-waived {
  background: #fef3c7;
  color: #b45309;
}

/* 未要求：用例没声明这一项，验收时天然视为满足 */
.g-none {
  background: #f8fafc;
  color: #cbd5e1;
}

.pill {
  border-radius: 999px;
  padding: 1px 9px;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}

.warn-panel {
  border-color: #fcd34d;
  background: #fffbeb;
}

.warn-text {
  color: #b45309;
  font-size: 12.5px;
  margin-bottom: 8px;
}

.shadow-block {
  margin-bottom: 12px;
}

.shadow-block h3 {
  font-size: 13px;
  color: #475569;
  margin-bottom: 6px;
}

.shadow-label {
  width: 110px;
  color: #64748b;
}

.run-detail {
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  padding: 9px 12px;
  margin-bottom: 7px;
}

.run-detail summary {
  cursor: pointer;
  display: flex;
  gap: 9px;
  align-items: center;
  font-size: 12.5px;
}

.kv {
  display: grid;
  grid-template-columns: 130px minmax(0, 1fr);
  gap: 3px 12px;
  font-size: 12px;
  padding-top: 9px;
  word-break: break-word;
}

.kv > div:nth-child(odd) {
  color: #94a3b8;
}

.limits {
  font-size: 12.5px;
  color: #475569;
  padding-left: 20px;
  line-height: 1.8;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.muted {
  color: #64748b;
  font-size: 12.5px;
}

.empty {
  padding: 8px 0;
}

.error-text {
  color: #b91c1c;
  font-size: 12.5px;
}
</style>
