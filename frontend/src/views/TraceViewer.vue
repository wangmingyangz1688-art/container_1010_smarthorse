<template>
  <div class="trace-page">
    <header class="trace-header">
      <div class="header-left">
        <h1>Trace 观测</h1>
        <p class="subtitle">
          按 run 排查“后端这一次到底做了什么”。只读，不含用户消息与地点身份。
        </p>
      </div>
      <div class="header-actions">
        <button class="ghost-btn" :disabled="loading" @click="refreshAll">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
        <button v-if="token" class="ghost-btn" @click="clearToken">清除令牌</button>
        <router-link class="ghost-btn" to="/">返回首页</router-link>
      </div>
    </header>

    <!-- 查看器未启用：直接告诉用户要改哪个开关，而不是一个空页面 -->
    <section v-if="capabilityChecked && !capabilityEnabled" class="panel notice">
      <h2>查看器未启用</h2>
      <p>
        后端当前 <code>TRACE_VIEWER_ENABLED=false</code>，观测接口按设计返回 404。
        在 <code>backend/.env</code> 中设置：
      </p>
      <pre>TRACE_VIEWER_ENABLED=true
TRACE_VIEWER_TOKEN=你的令牌</pre>
      <p class="muted">修改后需要重启后端进程（后端以 run_prod.py 启动，未开启 reload）。</p>
    </section>

    <!-- 令牌闸门：令牌只保存在页面内存，不写入 localStorage，也不进 URL -->
    <section v-else-if="!token" class="panel notice">
      <h2>需要访问令牌</h2>
      <p>
        请求头 <code>X-Trace-Viewer-Token</code>。令牌只保存在本页面内存中，刷新即清除，
        不写入 localStorage，也不会出现在 URL 里。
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
          placeholder="TRACE_VIEWER_TOKEN"
          aria-label="Trace 查看器令牌"
        />
        <button type="submit" class="primary-btn" :disabled="loading">进入</button>
      </form>
      <!-- 令牌是固定长度的随机串：把字符数与首尾空白显示出来，
           粘贴时多一个空格或漏一个字符都能当场发现，而不是只看到 403。 -->
      <p v-if="tokenDraft.length" class="muted token-hint">
        已输入 {{ tokenDraft.trim().length }} 个字符
        <template v-if="tokenDraft !== tokenDraft.trim()">
          （含首尾空白，提交时会自动去掉）
        </template>
      </p>
      <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
    </section>

    <template v-else>
      <p v-if="errorMessage" class="panel error-text">{{ errorMessage }}</p>

      <div class="trace-layout">
        <!-- 左侧：运行列表 -->
        <aside class="panel runs-panel">
          <div class="panel-head">
            <h2>最近运行</h2>
            <label class="archive-toggle">
              <input v-model="includeArchived" type="checkbox" @change="refreshAll" />
              <span>含归档</span>
            </label>
          </div>
          <p v-if="droppedEventCount > 0" class="warn-text">
            队列压力丢弃事件 {{ droppedEventCount }} 条（失败事件不会丢）
          </p>
          <p v-if="archivedCount > 0" class="muted">
            其中 {{ archivedCount }} 条已超出保留上限归档（仍可按 run_id 打开）
          </p>
          <p v-if="!runs.length" class="muted empty">暂无运行记录。跑一次规划后回到本页刷新。</p>
          <ul class="run-list">
            <li
              v-for="run in runs"
              :key="run.run_id"
              class="run-item"
              :class="{ active: run.run_id === selectedRunId }"
              @click="selectRun(run.run_id)"
            >
              <div class="run-line">
                <span class="clock">{{ formatClock(run.started_at) }}</span>
                <span class="mode">{{ run.execution_mode || '—' }}</span>
                <span class="badge" :class="`tone-${toneForStatus(run.status)}`">
                  {{ statusLabel(run.status) }}
                </span>
                <span v-if="run.archived" class="badge tone-neutral">归档</span>
              </div>
              <div class="run-line secondary">
                <span>{{ formatDuration(run.duration_ms) }}</span>
                <span>·</span>
                <span>{{ run.event_count }} 事件</span>
                <span v-if="run.error_count > 0" class="error-text">
                  · {{ run.error_count }} 错误
                </span>
              </div>
              <div v-if="run.error_code" class="run-line tertiary error-text">
                {{ run.error_code }}
              </div>
              <!-- 第一眼诊断：有失败或仍在运行时把结论直接顶到列表里，不用点进去才发现 -->
              <div
                v-if="run.error_count > 0 || run.status === 'running'"
                class="run-line headline"
                :class="run.error_count > 0 ? 'error-text' : 'muted'"
              >
                {{ summarizeRun(run).headline }}
              </div>
            </li>
          </ul>
        </aside>

        <!-- 右侧：运行详情 -->
        <main class="detail-area">
          <section v-if="!detail" class="panel notice">
            <p class="muted">从左侧选择一次运行查看时间轴与诊断。</p>
          </section>

          <template v-else>
            <!-- 顶部运行摘要 -->
            <section class="panel summary">
              <div class="summary-grid">
                <div class="summary-cell">
                  <span class="label">Run ID</span>
                  <span class="value mono">{{ detail.run.run_id }}</span>
                </div>
                <div class="summary-cell">
                  <span class="label">状态</span>
                  <span class="value">
                    <span class="badge" :class="`tone-${toneForStatus(detail.run.status)}`">
                      {{ statusLabel(detail.run.status) }}
                    </span>
                  </span>
                </div>
                <div class="summary-cell">
                  <span class="label">模式</span>
                  <span class="value">{{ detail.run.execution_mode || '—' }}</span>
                </div>
                <div class="summary-cell">
                  <span class="label">运行时长</span>
                  <span class="value">
                    {{ liveDurationText }}
                    <span v-if="isSelectedRunLive" class="live-dot" title="正在跟随，每次轮询都会刷新">●</span>
                  </span>
                </div>
                <div class="summary-cell">
                  <span class="label">节点完成</span>
                  <span class="value">{{ detail.run.completed_nodes.length }} 个</span>
                </div>
                <div class="summary-cell">
                  <span class="label">事件</span>
                  <span class="value">{{ detail.run.event_count }}</span>
                </div>
                <div class="summary-cell">
                  <span class="label">错误</span>
                  <span class="value" :class="{ 'error-text': detail.run.error_count > 0 }">
                    {{ detail.run.error_count }}
                  </span>
                </div>
                <div class="summary-cell">
                  <span class="label">LLM span</span>
                  <span class="value">{{ spanCounter.llm }}</span>
                </div>
                <div class="summary-cell">
                  <span class="label">工具 span</span>
                  <span class="value">{{ spanCounter.tool }}</span>
                </div>
              </div>
              <p v-if="currentNode" class="muted">
                最后进入的节点：<strong>{{ currentNode }}</strong>
                <span v-if="detail.run.status === 'running'">（仍在运行）</span>
              </p>
              <!-- 口径说明：这里的 span 计数与评测 observability_summary() 的
                   node/llm/tool call_count 同一套过滤（只统计 span_completed），
                   因此可以直接与评测报告里的数字对照。 -->
              <p class="muted">
                LLM / 工具 span 计数与评测报告同一口径（只计已完成的 span，
                节点生命周期事件不计入）。
              </p>
            </section>

            <div class="two-column">
              <!-- 中间：时间轴 -->
              <section class="panel timeline-panel">
                <div class="panel-head">
                  <h2>节点时间轴</h2>
                  <span class="lane-actions">
                    <button class="link-btn" @click="expandAllLanes">全部展开</button>
                    <button class="link-btn" @click="collapseAllLanes">全部折叠</button>
                </span>
                </div>
                <p class="muted lane-hint">
                  进行中的节点默认展开，可以看到它内部正在跑的 LLM 与工具调用；
                  已完成的节点默认折叠，点节点名可展开。
                </p>

                <div v-if="!nodeLanes.length" class="muted empty">
                  本次运行没有节点事件（可能是评测或 probe 的 Trace）。
                </div>

                <div v-else class="timeline">
                  <div class="axis">
                    <span
                      v-for="(tick, index) in axisTicks"
                      :key="index"
                      class="axis-tick"
                      :style="{ left: `${(index / (axisTicks.length - 1)) * 100}%` }"
                    >
                      {{ formatDuration(tick) }}
                    </span>
                  </div>

                  <template v-for="lane in nodeLanes" :key="lane.node">
                    <!-- 节点行：进行中显示斜纹并随时间生长，结束时才变实心 -->
                    <div class="lane node-lane">
                      <button
                        class="lane-label node-label"
                        :class="{ expandable: lane.children.length > 0 }"
                        :disabled="lane.children.length === 0"
                        :title="lane.children.length ? '展开/收起该节点的内部调用' : '该节点没有子调用'"
                        @click="toggleLane(lane.node)"
                      >
                        <span v-if="lane.children.length" class="caret">
                          {{ isExpanded(lane) ? '▾' : '▸' }}
                        </span>
                        <span v-else class="caret placeholder"></span>
                        {{ lane.node }}
                      </button>
                      <div class="lane-track">
                        <div
                          class="bar"
                          :class="[
                            `tone-${lane.kind === 'running' ? 'running' : lane.failed ? 'error' : 'success'}`,
                          ]"
                          :style="{ left: `${lane.leftPercent}%`, width: `${lane.widthPercent}%` }"
                          :title="`${lane.node} ${formatDuration(lane.durationMs)}`"
                        ></div>
                        <span
                          class="bar-duration"
                          :style="{ left: `${Math.min(lane.leftPercent + lane.widthPercent, 90)}%` }"
                        >
                          <span class="time-text">{{ formatDuration(lane.durationMs) }}</span>
                          <span v-if="lane.kind === 'running'" class="running-tag">进行中</span>
                          <span
                            v-else-if="lane.children.length"
                            class="child-count"
                            :title="`${lane.children.length} 次内部调用`"
                          >
                            {{ lane.children.length }} 次
                          </span>
                        </span>
                      </div>
                    </div>

                    <!-- 时间归属：真实接口 vs 模型。这是"慢在哪"的直接答案 -->
                    <div v-if="isExpanded(lane) && lane.children.length" class="lane spend-lane">
                      <span class="lane-label spend-label">时间归属</span>
                      <span class="spend-text">
                        <span class="origin-dot origin-external"></span>
                        真实接口 {{ formatDuration(externalCallSummary(lane).externalMs) }}
                        （{{ externalCallSummary(lane).externalCount }} 次）
                        ·
                        <span class="origin-dot origin-model"></span>
                        模型 {{ formatDuration(externalCallSummary(lane).modelMs) }}
                        （{{ externalCallSummary(lane).modelCount }} 次）
                      </span>
                    </div>

                    <!-- 子任务行：节点内部真实发生的 LLM / 工具调用，逐条画出来 -->
                    <div
                      v-for="child in isExpanded(lane) ? lane.children : []"
                      :key="child.key"
                      class="lane sub-lane"
                    >
                      <span class="lane-label sub-label" :title="child.chain.join(' → ')">
                        <span
                          class="origin-dot"
                          :class="child.external ? 'origin-external' : 'origin-model'"
                        ></span>
                        <span class="sub-name">{{ clampLabel(shortComponent(child.component)) }}</span>
                        <span v-if="child.external" class="origin-tag external-tag">接口</span>
                        <span v-else-if="child.kind === 'llm'" class="origin-tag model-tag">模型</span>
                      </span>
                      <div class="lane-track sub-track">
                        <div
                          class="bar sub-bar"
                          :class="[
                            `tone-${child.running ? 'running' : child.failed ? 'error' : child.external ? 'external' : child.kind === 'llm' ? 'llm' : 'tool'}`,
                          ]"
                          :style="{ left: `${child.leftPercent}%`, width: `${child.widthPercent}%` }"
                          :title="childTitle(child)"
                        ></div>
                        <span
                          class="bar-duration sub-duration"
                          :style="{ left: `${Math.min(child.leftPercent + child.widthPercent, 88)}%` }"
                        >
                          {{ formatDuration(child.durationMs) }}
                          <span v-if="child.failed" class="sub-error">
                            {{ child.detail || child.errorCode }}
                          </span>
                        </span>
                      </div>
                    </div>
                  </template>
                </div>

                <ul class="legend">
                  <li><i class="dot tone-running"></i>进行中</li>
                  <li><i class="dot tone-success"></i>成功</li>
                  <li><i class="dot tone-error"></i>错误</li>
                  <li><i class="dot tone-warn"></i>降级 / 跳过</li>
                </ul>
              </section>

              <!-- 右侧：诊断 -->
              <section class="panel diagnose-panel">
                <div class="panel-head">
                  <h2>诊断</h2>
                  <span v-if="!diagnoseRows.length" class="muted">无失败</span>
                </div>

                <div v-if="!diagnoseRows.length" class="muted empty">
                  本次运行没有失败或降级事件。
                </div>

                <template v-else>
                  <ul class="diagnose-list">
                    <li v-for="row in diagnoseRows" :key="row.code" class="diagnose-item">
                      <div class="diagnose-head">
                        <span class="badge tone-error">{{ row.code }}</span>
                        <span class="count">× {{ row.count }}</span>
                      </div>
                      <ul v-if="row.details.length" class="detail-list">
                        <li v-for="item in row.details" :key="item.detail">
                          <span class="detail-name">{{ item.detail }}</span>
                          <span class="detail-label">{{ detailLabel(item.detail) }}</span>
                          <span class="count">× {{ item.count }}</span>
                        </li>
                      </ul>
                    </li>
                  </ul>

                  <div v-if="providerGroups.length" class="provider-block">
                    <h3>失败调用分布</h3>
                    <div v-for="group in providerGroups" :key="group.provider" class="provider">
                      <span class="provider-name">{{ group.provider }}</span>
                      <ul>
                        <li v-for="op in group.operations" :key="op.operation">
                          {{ op.operation }} × {{ op.count }}
                        </li>
                      </ul>
                    </div>
                    <p class="muted">
                      平均失败耗时 {{ formatDuration(detail.derived.average_failed_duration_ms) }}
                      · 可重试 {{ detail.derived.retryable_failure_count }}
                      · 已观察重试 {{ detail.derived.observed_retry_count }}
                    </p>
                  </div>

                  <p v-if="dangling" class="warn-text">
                    有 {{ detail.derived.dangling_spans.length }} 个 span 没有正常收尾
                    （通常是协作式 deadline 在调用返回后才截断）。
                  </p>
                </template>
              </section>
            </div>

            <!-- Raw Events：默认折叠，排查时再展开 -->
            <section class="panel raw-panel">
              <button class="raw-toggle" @click="showRaw = !showRaw">
                {{ showRaw ? '收起' : '展开' }} Raw Events（{{ detail.events.length }} 条）
              </button>
              <div v-if="showRaw" class="raw-body">
                <p class="muted">
                  原始脱敏事件，按 sequence 排序。这里能看到每个节点的 started / completed 与
                  span 的 kind、耗时和错误码。
                </p>
                <table class="raw-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>elapsed</th>
                      <th>event</th>
                      <th>component</th>
                      <th>status</th>
                      <th>error</th>
                      <th>detail</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="event in detail.events" :key="`${event.sequence}-${event.event}`">
                      <td class="mono">{{ event.sequence ?? '—' }}</td>
                      <td class="mono">{{ formatDuration(event.elapsed_ms) }}</td>
                      <td class="mono">{{ event.event }}</td>
                      <td class="mono">{{ event.component }}</td>
                      <td>
                        <span class="badge" :class="`tone-${toneForStatus(event.status)}`">
                          {{ event.status }}
                        </span>
                      </td>
                      <td class="mono error-text">{{ event.error_code || '—' }}</td>
                      <td class="mono detail-cell">{{ metadataSummary(event) }}</td>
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
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

import {
  ApiError,
  getTraceRun,
  getTraceRunEvents,
  getTraceViewerCapability,
  listTraceRuns,
} from '@/services/api'
import type {
  TraceEvent,
  TraceNodeLane,
  TraceRunDetailResponse,
  TraceRunSummary,
  TraceSubLane,
} from '@/types'
import {
  buildAxisTicks,
  buildNodeLanes,
  currentNodeName,
  detailBreakdown,
  detailLabel,
  externalCallSummary,
  formatClock,
  formatDuration,
  lastSequence,
  mergeRunEvents,
  providerBreakdown,
  spanCounts,
  statusLabel,
  summarizeRun,
  toneForStatus,
  totalDurationMs,
} from '@/utils/trace'

const capabilityChecked = ref(false)
const capabilityEnabled = ref(false)
const token = ref('')
const tokenDraft = ref('')
const runs = ref<TraceRunSummary[]>([])
const selectedRunId = ref('')
const detail = ref<TraceRunDetailResponse | null>(null)
const droppedEventCount = ref(0)
const includeArchived = ref(false)
const loading = ref(false)
const errorMessage = ref('')
const showRaw = ref(false)
let pollTimer: ReturnType<typeof setInterval> | null = null

const nodeLanes = computed(() => {
  if (!detail.value) return []
  const total = totalDurationMs(
    detail.value.events,
    detail.value.run.duration_ms
  )
  return buildNodeLanes(
    detail.value.derived.node_timeline,
    detail.value.events,
    total
  )
})

/**
 * 展开状态：进行中的节点**默认展开**（你最想看的就是它此刻在干什么），
 * 已完成的节点默认折叠。用户手动点过的节点以手动状态优先。
 */
const laneOverrides = ref<Record<string, boolean>>({})

function isExpanded(lane: TraceNodeLane): boolean {
  const manual = laneOverrides.value[lane.node]
  if (manual !== undefined) return manual
  return lane.kind === 'running'
}

function toggleLane(node: string) {
  laneOverrides.value = {
    ...laneOverrides.value,
    [node]: !isExpanded(
      nodeLanes.value.find((lane) => lane.node === node) || {
        kind: 'node',
      } as TraceNodeLane
    ),
  }
}

/** 展开所有节点（节点多时不必一个个点） */
function expandAllLanes() {
  const next: Record<string, boolean> = {}
  for (const lane of nodeLanes.value) next[lane.node] = true
  laneOverrides.value = next
}

function collapseAllLanes() {
  const next: Record<string, boolean> = {}
  for (const lane of nodeLanes.value) next[lane.node] = false
  laneOverrides.value = next
}

/** 子任务标签：只保留最后一段，避免 planner.tool.xxx 这种长前缀挤掉信息 */
/**
 * 子任务的显示名。
 *
 * 目标是**保留区分度最高的部分**：同一个节点里往往有 5 条 `planner.llm.search`
 * 和 5 条 `tool.amap.mcp.agent_maps_text_search`，如果把 `amap` 这类提供方前缀
 * 放前面、把操作名截掉，就只剩一堆 `amap.sea…` 完全看不出区别。
 *
 * 完整名与完整调用链都在 title 里（悬停可见），这里只求一眼能分辨。
 */
function shortComponent(component: string): string {
  const raw = (component || '').trim()
  if (!raw) return 'unknown'
  const parts = raw.split('.')
  if (parts[0] === 'planner') return parts.slice(1).join('.')
  if (parts[0] === 'tool' && parts.length >= 3) {
    // tool.<provider>.<transport>.<operation...> → 操作名（区分度最高）
    const operation = parts.slice(3).join('.') || parts[2]
    return operation.replace(/^agent_maps_/, 'maps_')
  }
  return raw
}

/** 名字过长时保留前若干字符；完整名在 title 里 */
const SUB_LABEL_MAX = 17
function clampLabel(text: string): string {
  return text.length > SUB_LABEL_MAX ? `${text.slice(0, SUB_LABEL_MAX - 1)}…` : text
}

function childTitle(child: TraceSubLane): string {
  // 第一行给完整调用链（界面上名字会截断），第二行给耗时与失败原因
  const lines = [child.chain.join(' → ')]
  const bits = [formatDuration(child.durationMs)]
  if (child.external) bits.push(`真实接口 · provider=${child.provider}`)
  else if (child.kind === 'llm') bits.push('模型调用（非外部接口）')
  if (child.running) bits.push('仍在进行')
  if (child.failed) bits.push(child.detail || child.errorCode)
  lines.push(bits.join(' · '))
  return lines.join('\n')
}

const axisTicks = computed(() => {
  if (!detail.value) return []
  const total = totalDurationMs(detail.value.events, detail.value.run.duration_ms)
  return buildAxisTicks(total, 5)
})

const diagnoseRows = computed(() =>
  detailBreakdown(detail.value?.events)
)
const archivedCount = computed(
  () => runs.value.filter((run) => run.archived).length
)
const providerGroups = computed(() => providerBreakdown(detail.value?.derived))
const dangling = computed(() => (detail.value?.derived.dangling_spans.length || 0) > 0)
const currentNode = computed(() => currentNodeName(detail.value?.derived))

/**
 * 实时验证用的秒表。
 *
 * 进行中的运行没有服务端 duration_ms（它是收尾时才写入的），所以这里以
 * "拿到详情的本地时刻"为起点，每次轮询刷新都重算一次。数字在走 = 前端确实在跟随；
 * 它同时也是排查"卡了多久"的直接读数。
 */
const detailFetchedAt = ref(0)
const clockNow = ref(Date.now())
const isSelectedRunLive = computed(() => currentRunStatus() === 'running')

const liveDurationText = computed(() => {
  if (!detail.value) return '—'
  if (!isSelectedRunLive.value) {
    return formatDuration(detail.value.run.duration_ms)
  }
  if (!detailFetchedAt.value) return '进行中…'
  const elapsed = detail.value.run.duration_ms ?? 0
  return formatDuration(elapsed + (clockNow.value - detailFetchedAt.value))
})

/** 与评测口径一致的三类 span 计数，节点事件不计入 */
const spanCounter = computed(() => spanCounts(detail.value?.events))

function metadataSummary(event: TraceEvent): string {
  const metadata = event.metadata || {}
  const parts: string[] = []
  if (metadata.node) parts.push(`node=${metadata.node}`)
  if (metadata.kind) parts.push(`kind=${metadata.kind}`)
  if (metadata.provider) parts.push(`provider=${metadata.provider}`)
  if (metadata.tool_error_detail) parts.push(`detail=${metadata.tool_error_detail}`)
  if (metadata.passed !== undefined) parts.push(`passed=${metadata.passed}`)
  if (metadata.score !== undefined) parts.push(`score=${metadata.score}`)
  if (metadata.issue_count !== undefined) parts.push(`issues=${metadata.issue_count}`)
  if (Array.isArray(metadata.error_codes) && metadata.error_codes.length) {
    parts.push(`codes=${(metadata.error_codes as string[]).join(',')}`)
  }
  if (typeof event.duration_ms === 'number') {
    parts.push(`dur=${formatDuration(event.duration_ms)}`)
  }
  return parts.join(' · ') || '—'
}

/** 令牌提交后应显示的字符数，供 403 提示使用（tokenDraft 会被清空）。 */
const submittedTokenLength = ref(0)

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 404) {
      return '查看器已关闭或接口不存在（404）。请确认后端 TRACE_VIEWER_ENABLED=true 并已重启。'
    }
    if (error.status === 403) {
      return `令牌无效（403）。后端拒绝了本次提交的 ${submittedTokenLength.value} 个字符：请清空后重新粘贴 TRACE_VIEWER_TOKEN，注意不要带上多余空格或换行。`
    }
    if (error.status === 503) return '后端 Trace 查看器配置不完整（503）。'
    return error.message
  }
  return error instanceof Error ? error.message : String(error)
}

async function loadCapability() {
  try {
    const capability = await getTraceViewerCapability()
    capabilityEnabled.value = capability.enabled
  } catch (error) {
    capabilityEnabled.value = false
    errorMessage.value = describeError(error)
  } finally {
    capabilityChecked.value = true
  }
}

async function loadRuns() {
  if (!token.value) return
  try {
    const response = await listTraceRuns(token.value, 50, includeArchived.value)
    runs.value = response.runs
    droppedEventCount.value = response.dropped_event_count
    errorMessage.value = ''
    if (!selectedRunId.value && runs.value.length) {
      await selectRun(runs.value[0].run_id)
    }
  } catch (error) {
    errorMessage.value = describeError(error)
  }
}

async function loadDetail(runId: string) {
  if (!token.value || !runId) return
  try {
    detail.value = await getTraceRun(token.value, runId)
    detailFetchedAt.value = Date.now()
    clockNow.value = Date.now()
    errorMessage.value = ''
  } catch (error) {
    detail.value = null
    errorMessage.value = describeError(error)
  }
}

/**
 * 只取新事件并**累加**到当前运行上，用于轮询。
 *
 * 走 `?after_seq=N` 而不是重新拉全量详情：一次 91 条事件的运行如果每次轮询
 * 都全量重传，既是无谓流量，也会让"新事件"淹没在重复数据里看不出变化。
 * 运行已结束时仍会补一次，避免"跑完那一瞬间停止轮询"导致终态事件丢失。
 */
async function followRun(runId: string) {
  if (!token.value || !runId) return
  const current = detail.value
  if (!current || current.run.run_id !== runId) {
    await loadDetail(runId)
    return
  }
  const after = lastSequence(current.events)
  try {
    const response = await getTraceRunEvents(token.value, runId, after)
    const incoming = response.events || []
    if (incoming.length) {
      detail.value = {
        ...current,
        events: mergeRunEvents(current.events, incoming),
      }
    }
    // 终态在列表里更新得比较慢，用事件里的终态事件同步一次摘要
    const finalEvent = incoming.find((event) => event.event === 'run_finalized')
    if (finalEvent) {
      await refreshRunSummary(runId)
    }
  } catch (error) {
    errorMessage.value = describeError(error)
  }
}

/** 只刷新列表里某一条运行的摘要行（终态、错误数、耗时） */
async function refreshRunSummary(_runId: string) {
  if (!token.value) return
  try {
    const response = await listTraceRuns(token.value, 50, includeArchived.value)
    runs.value = response.runs
  } catch {
    // 摘要刷新失败不影响已渲染的事件
  }
}

async function selectRun(runId: string) {
  selectedRunId.value = runId
  showRaw.value = false
  await loadDetail(runId)
}

async function refreshAll() {
  loading.value = true
  try {
    await loadRuns()
    if (selectedRunId.value) await loadDetail(selectedRunId.value)
  } finally {
    loading.value = false
  }
}

async function unlock() {
  const candidate = tokenDraft.value.trim()
  if (!candidate) return
  submittedTokenLength.value = candidate.length
  token.value = candidate
  tokenDraft.value = ''
  loading.value = true
  try {
    await loadRuns()
  } finally {
    loading.value = false
  }
}

function clearToken() {
  token.value = ''
  runs.value = []
  detail.value = null
  selectedRunId.value = ''
  errorMessage.value = ''
}

/**
 * 轮询策略：跟随当前打开的那条运行，而不是"列表里有没有 running"。
 *
 * 之前的实现有两个问题：
 * 1. 只要列表里存在任意 running 就按固定 2 秒全量刷新，点开的运行结束后仍继续；
 * 2. 点开的那条运行一结束就停止轮询，终态事件可能永远补不上（"抓拍"而非"跟随"）。
 * 现在：正在看的那条还在跑 → 高频增量跟随；它结束后再补一次收尾，然后停。
 */
const POLL_RUNNING_MS = 600
const POLL_SETTLE_MS = 1500
const POLL_SETTLE_ROUNDS = 4

let pollMode: 'running' | 'settling' | 'idle' = 'idle'
let settleRounds = 0

function currentRunStatus(): string {
  if (!detail.value) return 'unknown'
  const fromList = runs.value.find((run) => run.run_id === detail.value?.run.run_id)
  return fromList?.status || detail.value.run.status || 'unknown'
}

function stopPolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  pollMode = 'idle'
  settleRounds = 0
}

function startPolling(intervalMs: number, mode: 'running' | 'settling') {
  if (pollTimer !== null) clearInterval(pollTimer)
  pollMode = mode
  pollTimer = setInterval(() => {
    void pollTick()
  }, intervalMs)
}

async function pollTick() {
  if (!token.value) {
    stopPolling()
    return
  }
  const runId = selectedRunId.value
  if (!runId) {
    void refreshAll()
    return
  }
  await followRun(runId)
  clockNow.value = Date.now()

  if (pollMode === 'running') {
    // 仍在跑：保持高频。列表摘要偶尔刷新即可（终态时才必须刷新）。
    if (currentRunStatus() === 'running') return
    settleRounds = 0
    startPolling(POLL_SETTLE_MS, 'settling')
    return
  }

  // settling：刚结束，补几轮把终态事件与摘要补齐，然后停。
  settleRounds += 1
  if (settleRounds >= POLL_SETTLE_ROUNDS) stopPolling()
}

/** 选中一条运行后按其真实状态启动跟随 */
function syncPolling() {
  if (!token.value || !selectedRunId.value) {
    stopPolling()
    return
  }
  if (currentRunStatus() === 'running') {
    if (pollMode !== 'running') startPolling(POLL_RUNNING_MS, 'running')
    return
  }
  if (pollMode === 'idle') {
    settleRounds = 0
    startPolling(POLL_SETTLE_MS, 'settling')
  }
}

onMounted(async () => {
  await loadCapability()
})

onUnmounted(() => {
  stopPolling()
})

// 运行状态变化时同步轮询开关
watch([runs, token, selectedRunId], syncPolling, { deep: false })
</script>

<style scoped>
.trace-page {
  min-height: 100vh;
  background: #f1f5f9;
  padding: 24px;
  color: #0f172a;
}

.trace-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.trace-header h1 {
  font-size: 22px;
  font-weight: 700;
}

.subtitle {
  color: #64748b;
  font-size: 13px;
  margin-top: 4px;
}

.header-actions {
  display: flex;
  gap: 8px;
}

.panel {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 16px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05);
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

.notice code {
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

/* 令牌是随机串，用等宽字体便于核对，并禁用浏览器自带的密码管理图标 */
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

.trace-layout {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.runs-panel {
  max-height: calc(100vh - 140px);
  overflow-y: auto;
}

.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 10px;
}

.panel-head h2 {
  font-size: 15px;
}

.archive-toggle {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: #64748b;
  cursor: pointer;
}

.run-list {
  list-style: none;
}

.run-item {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 8px 10px;
  margin-bottom: 8px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.run-item:hover {
  border-color: #93c5fd;
}

.run-item.active {
  border-color: #2563eb;
  background: #eff6ff;
}

.run-line {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.run-line.secondary,
.run-line.tertiary {
  color: #64748b;
  margin-top: 2px;
}

.run-line.tertiary {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.run-line.headline {
  margin-top: 3px;
  font-weight: 600;
}



/* 调用来源区分：接口实心、模型斜纹 */
.bar.tone-external {
  background: #0ea5e9;
}

.bar.tone-llm {
  background-image: repeating-linear-gradient(
    45deg,
    #a855f7 0,
    #a855f7 4px,
    #c4a0f7 4px,
    #c4a0f7 8px
  );
}

.origin-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 2px;
  margin-right: 4px;
  vertical-align: middle;
}

.origin-external {
  background: #0ea5e9;
}

.origin-model {
  background: #a855f7;
}

.origin-tag {
  font-size: 9px;
  padding: 0 3px;
  border-radius: 3px;
  margin-left: 4px;
  vertical-align: middle;
}

.external-tag {
  background: #e0f2fe;
  color: #0369a1;
}

.model-tag {
  background: #f3e8ff;
  color: #7e22ce;
}

.spend-lane {
  margin: 2px 0 6px;
}

.spend-label {
  font-size: 10px;
  color: #94a3b8;
  padding-left: 12px;
}

.spend-text {
  font-size: 10px;
  color: #475569;
  grid-column: 2;
}

/* 时间轴是这块的主角，未到堆叠断点前也保证可用宽度 */
.timeline-panel {
  min-width: 420px;
}

/* 两级时间轴 */
.lane-actions {
  display: flex;
  gap: 8px;
}

.link-btn {
  background: none;
  border: none;
  color: #2563eb;
  font-size: 11px;
  cursor: pointer;
  padding: 0;
}

.lane-hint {
  margin: -4px 0 10px;
}

.node-lane .node-label {
  background: none;
  border: none;
  cursor: default;
  display: flex;
  align-items: center;
  gap: 3px;
  justify-content: flex-end;
  width: 100%;
  padding: 0;
  color: #475569;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
}

.node-lane .node-label.expandable {
  cursor: pointer;
  color: #1e293b;
  font-weight: 600;
}

.node-lane .node-label.expandable:hover {
  color: #2563eb;
}

.caret {
  font-size: 9px;
  width: 9px;
  display: inline-block;
}

.caret.placeholder {
  visibility: hidden;
}

.sub-lane {
  margin-bottom: 3px;
}

.sub-label {
  font-size: 10px;
  color: #94a3b8;
  padding-left: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 2px;
  min-width: 0;
}

.sub-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sub-track {
  height: 10px;
  background: #fbfdff;
}

.sub-bar {
  top: 1px;
  height: 8px;
  border-radius: 2px;
}

/* LLM 与工具用不同色系，便于在子泳道里区分"在等模型"还是"在等外部接口" */
.bar.tone-llm {
  background: #a855f7;
}

.bar.tone-tool {
  background: #0ea5e9;
}

.sub-duration {
  font-size: 9px;
  color: #94a3b8;
}

.sub-error {
  color: #b91c1c;
  margin-left: 4px;
}

.running-tag {
  color: #1d4ed8;
  margin-left: 4px;
}

.child-count {
  color: #94a3b8;
  margin-left: 4px;
}

/* 节点条在进行中时用斜纹表示"还在生长"，结束时才变实心 */
.bar.tone-running {
  background-image: repeating-linear-gradient(
    45deg,
    rgba(255, 255, 255, 0.55) 0,
    rgba(255, 255, 255, 0.55) 4px,
    rgba(255, 255, 255, 0) 4px,
    rgba(255, 255, 255, 0) 8px
  );
}

/* 跟随指示：数字在走 = 前端正在增量轮询该运行 */
.live-dot {
  color: #2563eb;
  font-size: 10px;
  margin-left: 4px;
  animation: live-pulse 1.2s ease-in-out infinite;
}

@keyframes live-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.25; }
}

.mode {
  color: #475569;
}

.badge {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  border: 1px solid transparent;
}

.tone-running {
  background: #dbeafe;
  color: #1d4ed8;
  border-color: #bfdbfe;
}

.tone-success {
  background: #dcfce7;
  color: #15803d;
  border-color: #bbf7d0;
}

.tone-error {
  background: #fee2e2;
  color: #b91c1c;
  border-color: #fecaca;
}

.tone-warn {
  background: #fef3c7;
  color: #b45309;
  border-color: #fde68a;
}

.tone-neutral {
  background: #f1f5f9;
  color: #475569;
  border-color: #e2e8f0;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
}

.summary-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.summary-cell .label {
  font-size: 11px;
  color: #64748b;
}

.summary-cell .value {
  font-size: 13px;
  font-weight: 600;
  word-break: break-all;
}

.two-column {
  display: grid;
  /* 诊断栏内容通常只有几行，所以让时间轴拿到大部分宽度；
     诊断栏给一个下限，避免宽屏下被压成一条窄缝 */
  grid-template-columns: minmax(0, 2.6fr) minmax(280px, 0.85fr);
  gap: 16px;
  margin-top: 16px;
}

.timeline {
  position: relative;
  padding-top: 26px;
}

.axis {
  position: relative;
  height: 16px;
  border-bottom: 1px solid #e2e8f0;
  margin-bottom: 10px;
}

.axis-tick {
  position: absolute;
  transform: translateX(-50%);
  font-size: 10px;
  color: #94a3b8;
  top: 0;
}

.lane {
  display: grid;
  grid-template-columns: 232px minmax(0, 1fr);
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.lane-label {
  font-size: 11px;
  color: #475569;
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.lane-track {
  position: relative;
  height: 18px;
  background: #f8fafc;
  border-radius: 4px;
}

.bar {
  position: absolute;
  top: 3px;
  height: 12px;
  border-radius: 3px;
  min-width: 3px;
}

.bar.tone-success {
  background: #22c55e;
}

.bar.tone-error {
  background: #ef4444;
}

.bar.tone-running {
  background: repeating-linear-gradient(
    45deg,
    #60a5fa,
    #60a5fa 5px,
    #93c5fd 5px,
    #93c5fd 10px
  );
}

.bar-duration {
  position: absolute;
  top: 0;
  right: 0;
  /* 靠右对齐到轨道末尾：节点条接近满宽时文案不再被容器裁掉 */
  display: flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  font-size: 10px;
  color: #64748b;
  white-space: nowrap;
  margin-left: 4px;
}

.bar-duration .time-text {
  flex: 0 0 auto;
}

/* 计数在空间不足时优先省略，而不是把时间挤出去 */
.bar-duration .child-count {
  flex: 0 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 标签需要压在节点条上方，避免被绿色条覆盖 */
.node-lane .lane-track {
  position: relative;
}

.node-lane .bar-duration {
  z-index: 1;
  background: linear-gradient(90deg, rgba(255, 255, 255, 0) 0, #fff 12px);
  padding-left: 12px;
}

.legend {
  display: flex;
  gap: 14px;
  list-style: none;
  margin-top: 12px;
  font-size: 11px;
  color: #64748b;
}

.legend li {
  display: flex;
  align-items: center;
  gap: 4px;
}

.dot {
  width: 9px;
  height: 9px;
  border-radius: 2px;
  display: inline-block;
}

.dot.tone-running {
  background: #60a5fa;
}

.dot.tone-success {
  background: #22c55e;
}

.dot.tone-error {
  background: #ef4444;
}

.dot.tone-warn {
  background: #f59e0b;
}

.diagnose-list {
  list-style: none;
}

.diagnose-item {
  padding: 8px 0;
  border-bottom: 1px dashed #e2e8f0;
}

.diagnose-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.diagnose-item .count {
  font-size: 12px;
  color: #475569;
}

.detail-list {
  list-style: none;
  margin: 6px 0 0 12px;
  border-left: 2px solid #fee2e2;
  padding-left: 10px;
}

.detail-list li {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-size: 11px;
  margin-bottom: 3px;
}

.detail-name {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: #b91c1c;
  font-weight: 600;
}

.detail-label {
  color: #64748b;
  flex: 1;
}

.provider-block {
  margin-top: 12px;
}

.provider-block h3 {
  font-size: 13px;
  margin-bottom: 6px;
}

.provider {
  margin-bottom: 8px;
}

.provider-name {
  font-size: 12px;
  font-weight: 600;
}

.provider ul {
  list-style: none;
  padding-left: 12px;
  font-size: 12px;
  color: #475569;
}

.raw-panel {
  margin-top: 16px;
}

.raw-toggle {
  background: none;
  border: none;
  color: #2563eb;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  padding: 0;
}

.raw-body {
  margin-top: 12px;
}

.raw-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11px;
  margin-top: 8px;
}

.raw-table th,
.raw-table td {
  border-bottom: 1px solid #e2e8f0;
  padding: 5px 6px;
  text-align: left;
  vertical-align: top;
}

.raw-table th {
  color: #64748b;
  font-weight: 600;
}

.detail-cell {
  color: #475569;
  max-width: 320px;
  word-break: break-all;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.muted {
  color: #94a3b8;
  font-size: 12px;
}

.empty {
  padding: 12px 0;
}

.error-text {
  color: #b91c1c;
  font-size: 12px;
}

.warn-text {
  color: #b45309;
  font-size: 12px;
}

@media (max-width: 1024px) {
  .trace-layout,
  .two-column {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
