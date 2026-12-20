<template>
  <div class="flow-page">
    <header class="flow-header">
      <div class="header-left">
        <h1>评测流程解剖</h1>
        <p class="subtitle">
          选一道题，从<strong>题目</strong>走到<strong>判定</strong>：每一步都显示真实数据。
          八步按「从具体到抽象」排列——前四步是具体产出，第五步起是规则本身，最后一步是全局数据流。
        </p>
        <p class="warn-line">
          注意：本页与其他页面不同，<strong>保留完整 plan</strong>（含 POI 名称与坐标）。
          数据范围是 <code>benchmark_fixture_data</code>——人工编写的用例请求与手工固定的 fixture，
          不是真实用户流量。
        </p>
      </div>
      <div class="header-actions">
        <router-link class="ghost-btn" to="/eval_result">评测概览</router-link>
        <router-link class="ghost-btn" to="/">返回首页</router-link>
      </div>
    </header>

    <!-- 未启用 -->
    <section v-if="capabilityChecked && !capabilityEnabled" class="panel notice">
      <h2>评测查看器未启用</h2>
      <p>后端当前 <code>EVAL_VIEWER_ENABLED=false</code>，数据接口按设计返回 404。</p>
      <pre>EVAL_VIEWER_ENABLED=true
EVAL_VIEWER_TOKEN=你的令牌</pre>
      <p class="muted">修改后需要重启后端进程（run_prod.py，未开启 reload）。</p>
    </section>

    <!-- 令牌闸门 -->
    <section v-else-if="tokenRequired && !token" class="panel notice">
      <h2>需要访问令牌</h2>
      <p>请求头 <code>X-Eval-Viewer-Token</code>，令牌只保存在本页面内存中。</p>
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
      <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
    </section>

    <template v-else>
      <p v-if="errorMessage" class="panel error-text">{{ errorMessage }}</p>

      <!-- 结构版本不匹配：后端比页面旧。不猜测、不硬渲染，直接说清楚要做什么。 -->
      <section v-if="flow && shapeMismatch" class="panel notice">
        <h2>后端代码比页面旧，需要重启后端</h2>
        <p>
          页面拿到的教学链路结构版本是
          <code>{{ flow.flow_schema_version || '（缺失，属于更早的版本）' }}</code>，
          而本页面要求 <code>{{ FLOW_SCHEMA_VERSION }}</code>。
        </p>
        <p>
          原因：后端以 <code>run_prod.py</code> 启动且 <code>reload=False</code>，
          改完 Python 代码必须重启进程才会生效。
        </p>
        <pre>cd /root/project/apps/smart-horse
pkill -f run_prod.py && sleep 1
./start_backend.sh</pre>
        <p class="muted">
          下面的内容可能缺字段或显示不准确，重启后再刷新本页即可。
        </p>
      </section>

      <!-- 选择器 -->
      <section class="panel picker">
        <div class="picker-row">
          <label>
            <span>报告</span>
            <select v-model="selectedReport" @change="onReportChange">
              <option v-for="r in reports" :key="r.name" :value="r.name">
                {{ r.name }}
              </option>
            </select>
          </label>
          <label>
            <span>用例</span>
            <select v-model="selectedCase" @change="onComboChange">
              <option v-for="cid in caseOptions" :key="cid" :value="cid">{{ cid }}</option>
            </select>
          </label>
          <label>
            <span>模式</span>
            <select v-model="selectedMode" @change="loadFlow">
              <option v-for="m in modeOptions" :key="m" :value="m">{{ m }}</option>
            </select>
          </label>
          <button class="ghost-btn" :disabled="loading" @click="loadFlow">
            {{ loading ? '加载中…' : '重新加载' }}
          </button>
        </div>
        <p class="muted picker-hint">
          用例列表取自该报告实际跑过的 (用例 × 模式) 组合，不是用例集全集。
          每道题在不同模式下的表现可能完全不同，切换模式对比很有价值。
        </p>
      </section>

      <div v-if="loading && !flow" class="panel muted">加载中…</div>

      <template v-if="flow">
        <!-- 运行概要常驻 -->
        <section class="panel run-summary">
          <div class="rs-item">
            <span class="rs-k">用例</span><span class="rs-v mono">{{ flow.case.case_id }}</span>
          </div>
          <div class="rs-item">
            <span class="rs-k">模式</span><span class="rs-v">{{ flow.run.mode }}</span>
          </div>
          <div class="rs-item">
            <span class="rs-k">状态</span>
            <span class="rs-v">
              <span class="pill" :class="statusTone(flow.run.status)">{{ flow.run.status }}</span>
            </span>
          </div>
          <div class="rs-item">
            <span class="rs-k">验收</span>
            <span class="rs-v">
              <span class="pill" :class="flow.verdict.acceptance_passed ? 'tone-ok' : 'tone-bad'">
                {{ flow.verdict.acceptance_passed ? '通过' : '未通过' }}
              </span>
            </span>
          </div>
          <div class="rs-item">
            <span class="rs-k">耗时</span><span class="rs-v">{{ ms(flow.run.duration_ms) }}</span>
          </div>
          <div class="rs-item">
            <span class="rs-k">失败门</span>
            <span class="rs-v mono">{{ flow.verdict.acceptance_failures.join(', ') || '无' }}</span>
          </div>
          <div class="rs-item">
            <span class="rs-k">参与把关的门</span>
            <span class="rs-v">{{ participatingGates.length }} / 7</span>
          </div>
        </section>

        <!-- 阶段导航 -->
        <nav class="stage-rail">
          <button
            v-for="(s, i) in STAGES"
            :key="s.id"
            class="rail-item"
            :class="{ on: !expandAll && stage === i, done: !expandAll && i < stage }"
            @click="goStage(i)"
          >
            <span class="rail-idx">{{ i + 1 }}</span>
            <span class="rail-text">
              <b>{{ s.title }}</b>
              <em>{{ s.hint }}</em>
            </span>
          </button>
          <label class="expand-toggle">
            <input v-model="expandAll" type="checkbox" />
            <span>全部展开</span>
          </label>
        </nav>

        <div v-if="!expandAll" class="stage-nav">
          <button class="ghost-btn" :disabled="stage === 0" @click="goStage(stage - 1)">
            ← 上一步
          </button>
          <span class="muted">第 {{ stage + 1 }} / {{ STAGES.length }} 步：{{ STAGES[stage].title }}</span>
          <button
            class="primary-btn"
            :disabled="stage >= STAGES.length - 1"
            @click="goStage(stage + 1)"
          >
            下一步 →
          </button>
        </div>

        <!-- ① 题目 -->
        <section v-show="isVisible(0)" class="panel">
          <h2>① 题目：用例声明了什么</h2>
          <p class="lead">{{ flow.case.description }}</p>
          <div class="chips">
            <span v-for="t in flow.case.tags" :key="t" class="chip">{{ t }}</span>
          </div>

          <h3>用户输入（这道题模拟的请求）</h3>
          <div class="table-wrap">
            <table>
              <tbody>
                <tr v-for="(v, k) in flow.case.request" :key="k">
                  <td class="k">{{ k }}</td>
                  <td class="mono">{{ v === null ? 'null' : v }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <h3>用例期望 —— 每个字段实际意味着什么</h3>
          <div class="table-wrap">
            <table>
              <thead>
                <tr><th>字段</th><th>值</th><th>含义与后果</th></tr>
              </thead>
              <tbody>
                <tr v-for="row in expectedRows" :key="row.field">
                  <td class="mono">{{ row.field }}</td>
                  <td class="mono val">{{ row.value }}</td>
                  <td :class="{ 'strong-note': row.strong }">{{ row.meaning }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div
            class="callout"
            :class="participatingGates.length < 7 ? 'callout-warn' : 'callout-info'"
          >
            <b>这道题有 {{ participatingGates.length }} / 7 道门参与把关：</b>
            <span>{{ participatingGates.map((g) => g.label).join('、') || '（无）' }}</span>
            <div v-if="waivedGates.length" class="muted">
              另有 {{ waivedGates.length }} 道门<strong>不参与</strong>
              （{{ waivedGates.map((g) => g.label).join('、') }}）——
              它们仍会算出原始值，但不影响验收结论。
            </div>
            <div v-if="participatingGates.length === 1" class="muted">
              ⚠️ 只有 1 道门参与：这道题的判定强度很弱，实际上只等于在断言一个运行状态。
            </div>
          </div>
        </section>

        <!-- ② 冻结外部世界 -->
        <section v-show="isVisible(1)" class="panel">
          <h2>② 冻结外部世界：fixture 固定了什么</h2>
          <p v-if="!flow.fixture" class="muted">报告里没有找到该用例声明的 fixture。</p>
          <template v-else>
            <div class="kv-inline">
              <div><span class="k">fixture_id</span><span class="mono">{{ flow.fixture.fixture_id }}</span></div>
              <div>
                <span class="k">搜索范围</span>
                <span>{{ flow.fixture.search_scope?.city }} {{ flow.fixture.search_scope?.district }}</span>
              </div>
              <div>
                <span class="k">该 fixture 支持的模式</span>
                <span class="mono">{{ flow.fixture.available_modes.join(' / ') }}</span>
              </div>
            </div>

            <div v-if="emptyCandidatesTagged" class="callout callout-warn">
              <b>这道题带 <code>environment:empty_candidates</code> 标签。</b>
              <span>
                即<strong>用例作者声明</strong>这是一道"候选为空"的题。
                这是读用例标签得到的，<strong>不是从 fixture 数据反推的</strong>。
              </span>
            </div>
            <div v-else-if="environmentTags.length" class="callout callout-info">
              <b>这道题的环境类标签是 {{ environmentTags.join('、') }}</b>
              <span>它考的是这个环境，<strong>不是</strong>"候选为空"。</span>
            </div>

            <h3>固定回放提供的候选</h3>
            <div v-for="g in flow.fixture.candidate_groups" :key="g.group" class="cand-group">
              <div class="cand-head">{{ g.label }}（{{ g.count }} 个）</div>
              <p v-if="!g.count" class="muted">空</p>
              <div v-else class="table-wrap">
                <table>
                  <thead>
                    <tr><th>名称</th><th>类型</th><th>关键词</th><th>距离</th><th>坐标</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="(c, i) in g.items" :key="i">
                      <td>{{ c.name }}</td>
                      <td>{{ c.type }}</td>
                      <td class="mono">{{ c.keyword }}</td>
                      <td class="num">{{ c.distance }} m</td>
                      <td class="mono">{{ c.location?.longitude }}, {{ c.location?.latitude }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <div class="callout callout-info">
              <b>两条链路的候选形态不同——这里最容易被误读。</b>
              <span>
                本模式（<code>{{ flow.fixture.mode }}</code>）下结构化候选共
                <strong>{{ flow.fixture.structured_candidate_total ?? '—' }}</strong> 条；
                本 fixture 中提供结构化候选的模式：
                <code>{{ (flow.fixture.structured_modes || []).join(' / ') || '（无）' }}</code>。
              </span>
              <div class="muted">
                结构化候选（<code>poi_candidates</code>）供 <b>fast</b> 链路的确定性排程使用；
                <b>agent</b> 链路的候选以<strong>文本</strong>形式给出
                （<code>venue_results</code> / <code>restaurant_results</code>），由搜索 Agent 阅读。
                因此 agent 模式下"结构化候选 0 条"<strong>不代表没有候选</strong>，
                要结合下面的文本一起看。
              </div>
            </div>

            <h3>回放给两条链路的"文本结果"是不同的</h3>
            <div class="two-col">
              <div class="mini-card">
                <div class="mini-title">其他模式下的文本（这里显示 {{ flow.fixture.mode }}）</div>
                <p class="mono small">{{ flow.fixture.venue_results_text || '—' }}</p>
                <p class="mono small">{{ flow.fixture.restaurant_results_text || '—' }}</p>
              </div>
              <div class="mini-card">
                <div class="mini-title">天气 / 可用性（同样被固定）</div>
                <p class="mono small">{{ flow.fixture.weather_response || '—' }}</p>
                <p class="mono small">{{ jsonText(flow.fixture.availability_info) }}</p>
              </div>
            </div>

            <div class="callout callout-info">
              <b>runner 在这一步做了什么</b>
              <span>
                它用猴子补丁把<strong>高德服务、记忆服务、真实性 Skill 和两条上下文采集路径</strong>
                全部替换成回放实现（<code>evaluation/replay.py:212-254</code>）。
                因此外部世界被冻结，唯一在变的量是 <strong>Planner 与 LLM 的输出</strong>。
              </span>
              <div class="muted">
                强约束：未命中固定响应会抛 <code>ReplayMissError</code>，该次运行记为
                <code>error</code>，绝不会静默算成"低分"。
              </div>
            </div>
          </template>
        </section>

        <!-- ③ 跑一次 -->
        <section v-show="isVisible(2)" class="panel">
          <h2>③ 跑一次：实际执行与耗时构成</h2>
          <div class="kv-inline">
            <div><span class="k">run_id</span><span class="mono small">{{ flow.run.run_id }}</span></div>
            <div><span class="k">重复序号</span><span>{{ flow.run.repetition }}</span></div>
            <div><span class="k">总耗时</span><span>{{ ms(flow.run.duration_ms) }}</span></div>
            <div>
              <span class="k">节点 / LLM 调用</span>
              <span>
                {{ flow.run.observability.node?.call_count ?? '—' }} /
                {{ flow.run.observability.llm?.call_count ?? '—' }}
                （错误 {{ flow.run.observability.llm?.error_count ?? 0 }}）
              </span>
            </div>
          </div>

          <h3>LLM 调用耗时（按耗时至多排序）</h3>
          <p v-if="!llmRows.length" class="muted">没有 LLM 组件耗时数据。</p>
          <div v-else class="table-wrap">
            <table>
              <thead><tr><th>组件</th><th class="num">调用</th><th class="num">耗时</th><th class="bar">占 LLM 总耗时</th></tr></thead>
              <tbody>
                <tr v-for="row in llmRows" :key="row.name">
                  <td class="mono">{{ row.name }}</td>
                  <td class="num">{{ row.calls }}</td>
                  <td class="num">{{ ms(row.duration) }}</td>
                  <td class="bar">
                    <span class="bar-fill" :style="{ width: row.width + 'px' }"></span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-if="llmShare !== null" class="callout callout-info">
            <b>LLM 耗时占总耗时 {{ (llmShare * 100).toFixed(1) }}%</b>
            <span>
              这条链路的时间几乎全部花在模型调用上——代码、工具与质检加起来不到 1%。
              性能优化只有一个着力点。
            </span>
          </div>

          <h3>回放统计</h3>
          <div class="table-wrap">
            <table>
              <tbody>
                <tr v-for="(v, k) in flow.run.replay" :key="k">
                  <td class="k mono">{{ k }}</td>
                  <td class="mono">{{ v }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- ④ 系统产出了什么 -->
        <section v-show="isVisible(3)" class="panel">
          <h2>④ 系统产出了什么：真实方案</h2>

          <div class="signal-grid">
            <div class="signal" :class="flow.signals.timeline_is_empty ? 'tone-bad' : 'tone-ok'">
              <div class="s-k">时间轴节点数</div>
              <div class="s-v">{{ flow.signals.timeline_node_count }}</div>
            </div>
            <div class="signal" :class="flow.signals.quality_passed ? 'tone-ok' : 'tone-bad'">
              <div class="s-k">质检 passed / score</div>
              <div class="s-v">{{ flow.signals.quality_passed }} / {{ flow.signals.quality_score }}</div>
            </div>
            <div class="signal">
              <div class="s-k">质检 error / warning</div>
              <div class="s-v">{{ flow.signals.quality_error_count }} / {{ flow.signals.quality_warning_count }}</div>
            </div>
            <div class="signal" :class="flow.signals.place_nodes_locked ? 'tone-ok' : 'tone-warn'">
              <div class="s-k">非交通节点已落地</div>
              <div class="s-v">{{ flow.signals.place_nodes_locked }} / {{ flow.signals.place_node_count }}</div>
            </div>
            <div class="signal" :class="flow.signals.is_fallback_key_present ? 'tone-warn' : 'tone-na'">
              <div class="s-k">plan 里有 is_fallback 键？</div>
              <div class="s-v">{{ flow.signals.is_fallback_key_present ? '有' : '没有' }}</div>
            </div>
          </div>

          <div class="callout callout-info">
            <b>交付状态只看 is_fallback，不看你下面看到的任何质量数据。</b>
            <span>
              <code>is_fallback</code> 现在
              {{ flow.signals.is_fallback_key_present ? '存在' : '<b>不存在</b>' }}，
              值为 <code>{{ String(flow.plan.is_fallback) }}</code>。
              {{ flow.signals.is_fallback_key_present ? '' : '字段缺失时 plan.get() 返回 None，属于假值。' }}
            </span>
          </div>

          <h3>时间轴</h3>
          <p v-if="!timeline.length" class="muted">时间轴是空列表——方案里没有任何节点。</p>
          <div v-else class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>时间</th><th>类型</th><th>标题</th><th>地点</th><th class="num">花费</th>
                  <th>坐标</th><th>落地</th><th>需求匹配</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(it, i) in timeline" :key="i">
                  <td class="mono">{{ it.start_time }}-{{ it.end_time }}</td>
                  <td>{{ it.activity_type }}</td>
                  <td>{{ it.title }}</td>
                  <td>{{ it.venue_name || '—' }}</td>
                  <td class="num">{{ it.estimated_cost }}</td>
                  <td class="mono small">
                    {{ it.venue_location?.longitude }}, {{ it.venue_location?.latitude }}
                  </td>
                  <td>
                    <span v-if="it.poi_grounding_status" class="pill" :class="it.poi_grounding_status === 'locked' ? 'tone-ok' : 'tone-bad'">
                      {{ it.poi_grounding_status }}
                    </span>
                    <span v-else class="muted">—</span>
                  </td>
                  <td>{{ it.requirement_match_status || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="two-col">
            <div class="mini-card">
              <div class="mini-title">预算</div>
              <table class="tight">
                <tbody>
                  <tr v-for="(v, k) in planBudget" :key="k">
                    <td class="k">{{ k }}</td><td class="num">{{ v }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="mini-card">
              <div class="mini-title">POI 落地报告</div>
              <p class="mono small">{{ jsonText(flow.signals.poi_lock_report) }}</p>
              <div class="mini-title" style="margin-top: 8px">可执行动作</div>
              <p class="mono small">{{ (flow.plan.executable_actions || []).map((a: any) => a.action_type).join(', ') || '（无）' }}</p>
            </div>
          </div>

          <h3>质检问题</h3>
          <p v-if="!qualityIssues.length" class="muted">质检没有报出任何问题。</p>
          <ul v-else class="issue-list">
            <li v-for="(issue, i) in qualityIssues" :key="i">
              <span class="pill" :class="issue.severity === 'error' ? 'tone-bad' : 'tone-warn'">
                {{ issue.severity }}/{{ issue.category }}
              </span>
              <span>{{ issue.message }}</span>
            </li>
          </ul>
        </section>

        <!-- ⑤ 尺子逐门打分 -->
        <section v-show="isVisible(4)" class="panel">
          <h2>⑤ 尺子逐门打分</h2>
          <p class="lead">
            7 道门按固定顺序判定。每张卡片给出：<strong>规则原文</strong> →
            <strong>输入证据</strong> → <strong>原始结果</strong> → <strong>是否参与验收</strong>。
            「参与」= 通过或失败，会影响结论；「豁免 / 未要求」= 照样算出原始值，但不影响结论。
          </p>
          <div class="legend">
            <span><b class="g-ok">✓</b> 参与验收，且通过</span>
            <span><b class="g-bad">✗</b> 参与验收，且未通过</span>
            <span><b class="g-waived">△</b> 原始为假，但已豁免（不参与）</span>
            <span><b class="g-none">–</b> 本题未要求（不参与）</span>
          </div>

          <div v-for="gate in flow.gates" :key="gate.reason_code" class="gate-card" :class="'gate-' + gate.state">
            <div class="gate-head">
              <span class="gate-mark" :class="'g-' + gate.state">{{ stateMark(gate.state) }}</span>
              <b>{{ gate.label }}</b>
              <span class="mono muted">{{ gate.reason_code }}</span>
              <span
                class="pill"
                :class="
                  gate.participates_in_acceptance
                    ? gate.failed
                      ? 'tone-bad'
                      : 'tone-ok'
                    : 'tone-na'
                "
              >
                {{
                  gate.participates_in_acceptance
                    ? gate.failed
                      ? '参与·未通过'
                      : '参与·通过'
                    : gate.state === 'waived'
                      ? '已豁免'
                      : '未要求'
                }}
              </span>
            </div>
            <p class="gate-rule mono">{{ gate.rule }}</p>
            <p v-if="gate.note" class="gate-note">{{ gate.note }}</p>

            <!-- 期望状态 -->
            <div v-if="gate.reason_code === 'expected_status'" class="gate-body">
              <div class="kv-inline">
                <div><span class="k">用例声明</span><span class="mono">{{ gate.evidence.declared }}</span></div>
                <div><span class="k">实际状态</span><span class="mono">{{ gate.evidence.actual }}</span></div>
                <div><span class="k">是否相等</span><span class="mono">{{ gate.raw }}</span></div>
              </div>
            </div>

            <!-- 关键词 -->
            <div v-else-if="gate.reason_code === 'required_keywords'" class="gate-body">
              <template v-if="gate.evidence.required?.length">
                <div v-for="kw in gate.evidence.required" :key="kw" class="kw-block">
                  <div class="kw-head">
                    关键词 <code>{{ kw }}</code>
                    <span class="pill" :class="gate.evidence.hits?.[kw] ? 'tone-ok' : 'tone-bad'">
                      {{ gate.evidence.hits?.[kw] ? '命中' : '未命中' }}
                    </span>
                  </div>
                  <div class="table-wrap">
                    <table>
                      <thead><tr><th>出现位置</th><th>片段</th></tr></thead>
                      <tbody>
                        <tr v-for="(occ, i) in gate.evidence.occurrences?.[kw] || []" :key="i">
                          <td class="mono small">{{ occ.path }}</td>
                          <td class="mono small">{{ occ.snippet }}</td>
                        </tr>
                        <tr v-if="!(gate.evidence.occurrences?.[kw] || []).length">
                          <td colspan="2" class="muted">plan 里找不到这个关键词</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
                <div class="callout callout-warn">
                  <b>看清匹配范围：整个 plan 的 JSON 文本。</b>
                  <span>
                    所以像 <code>expected_keyword</code>、<code>poi_keyword</code>、
                    <code>hard_requirement</code> 这类<strong>系统自己写进去的元数据字段</strong>也算命中来源——
                    存在"自证式通过"的风险。
                  </span>
                </div>
              </template>
              <p v-else class="muted">这道题没有要求关键词。</p>
            </div>

            <!-- 活动类型 -->
            <div v-else-if="gate.reason_code === 'required_activity_types'" class="gate-body">
              <template v-if="gate.evidence.required?.length">
                <div class="kv-inline">
                  <div><span class="k">要求</span><span class="mono">{{ gate.evidence.required.join(', ') }}</span></div>
                  <div><span class="k">timeline 实际出现</span><span class="mono">{{ (gate.evidence.present || []).join(', ') || '（空）' }}</span></div>
                </div>
                <div class="table-wrap">
                  <table>
                    <thead><tr><th>要求类型</th><th>是否命中</th></tr></thead>
                    <tbody>
                      <tr v-for="(hit, k) in gate.evidence.hits" :key="k">
                        <td class="mono">{{ k }}</td>
                        <td>
                          <span class="pill" :class="hit ? 'tone-ok' : 'tone-bad'">{{ hit ? '命中' : '未命中' }}</span>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </template>
              <p v-else class="muted">这道题没有要求活动类型。</p>
            </div>

            <!-- 预算 -->
            <div v-else-if="gate.reason_code === 'budget_limit'" class="gate-body">
              <div v-if="gate.evidence.max_budget === null" class="callout callout-warn">
                <b>这道题没有声明 max_budget。</b>
                <span>
                  因此 <code>budget_passed</code> 恒为 true——
                  <strong>无论方案花多少钱，这道题都不会因此失败</strong>。
                  这就是"用例漏了最该检查的一项"。
                </span>
              </div>
              <div v-else class="kv-inline">
                <div><span class="k">上限</span><span class="mono">{{ gate.evidence.max_budget }}</span></div>
                <div><span class="k">实际总额</span><span class="mono">{{ gate.evidence.total }}</span></div>
                <div><span class="k">取值来源</span><span class="mono">{{ gate.evidence.source }}</span></div>
              </div>
            </div>

            <!-- POI 落地 -->
            <div v-else-if="gate.reason_code === 'grounded_poi_ratio'" class="gate-body">
              <div class="kv-inline">
                <div><span class="k">下限要求</span><span class="mono">{{ gate.evidence.min_required }}</span></div>
                <div><span class="k">实际比例</span><span class="mono">{{ gate.evidence.ratio }}</span></div>
              </div>
              <div v-if="gate.evidence.min_required === 0" class="callout callout-warn">
                <b>下限是 0.0，等于不检查。</b>
                <span>
                  注意 <code>_grounded_ratio</code> 对"没有任何非交通节点"返回 0.0，
                  而 <code>0.0 &gt;= 0.0</code> 成立——<strong>空方案在这一门上也算通过</strong>。
                </span>
              </div>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr><th>#</th><th>标题</th><th>类型</th><th>计入分母</th><th>有坐标</th><th>坐标</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="node in gate.evidence.nodes || []" :key="node.index">
                      <td>{{ node.index }}</td>
                      <td>{{ node.title }}</td>
                      <td>{{ node.activity_type }}</td>
                      <td>{{ node.counted_in_ratio ? '是' : '否（交通）' }}</td>
                      <td>{{ node.has_location }}</td>
                      <td class="mono small">{{ node.location?.longitude }}, {{ node.location?.latitude }}</td>
                    </tr>
                    <tr v-if="!(gate.evidence.nodes || []).length">
                      <td colspan="6" class="muted">timeline 为空，没有节点</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p class="muted small">
                交通节点不参与分母（<code>metrics.py:52-56</code>），所以它们的 (0,0)
                占位坐标对本门无影响。
              </p>
            </div>

            <!-- 时间轴 -->
            <div v-else-if="gate.reason_code === 'timeline_feasibility'" class="gate-body">
              <div class="kv-inline">
                <div><span class="k">用例是否要求</span><span class="mono">{{ gate.evidence.required_by_case }}</span></div>
                <div><span class="k">实际是否可行</span><span class="mono">{{ gate.evidence.feasible }}</span></div>
              </div>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr><th>#</th><th>时间</th><th>可解析</th><th>end ≥ start</th><th>与上一节点重叠</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="node in gate.evidence.node_checks || []" :key="node.index">
                      <td>{{ node.index }}</td>
                      <td class="mono small">{{ node.start_time }}-{{ node.end_time }}</td>
                      <td>{{ node.parsed }}</td>
                      <td>{{ node.end_ge_start }}</td>
                      <td>{{ node.overlaps_previous }}</td>
                    </tr>
                    <tr v-if="!(gate.evidence.node_checks || []).length">
                      <td colspan="5" class="muted">timeline 为空，没有节点可检查</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <!-- Validator -->
            <div v-else-if="gate.reason_code === 'validator'" class="gate-body">
              <div class="kv-inline">
                <div><span class="k">用例是否要求</span><span class="mono">{{ gate.evidence.required_by_case }}</span></div>
                <div><span class="k">质检 passed</span><span class="mono">{{ gate.evidence.passed }}</span></div>
                <div><span class="k">score</span><span class="mono">{{ gate.evidence.score }}</span></div>
                <div>
                  <span class="k">error / warning</span>
                  <span class="mono">
                    {{ gate.evidence.report?.error_count }} / {{ gate.evidence.report?.warning_count }}
                  </span>
                </div>
              </div>
              <p class="muted small">
                这一门读的是 <code>plan.quality_report.passed</code>——
                原始值已经在「④ 系统产出了什么」里展示过。
              </p>
            </div>
          </div>
        </section>

        <!-- ⑥ 状态怎么定 -->
        <section v-show="isVisible(5)" class="panel">
          <h2>⑥ 状态是怎么定出来的</h2>
          <p class="lead">
            终态由 <code>planner_harness.py:29-61</code> 唯一决定，只有四条路径。
            <strong>质检结果不参与</strong>——这是最容易误解的一点。
          </p>

          <div class="branches">
            <div
              v-for="b in flow.status_decision.branches"
              :key="b.id"
              class="branch"
              :class="[b.taken ? 'branch-taken' : '', 'st-' + b.status]"
            >
              <div class="branch-head">
                <span class="pill" :class="statusTone(b.status)">{{ b.status }}</span>
                <span v-if="b.taken" class="taken-tag">本次走的是这一支</span>
              </div>
              <div class="branch-cond">{{ b.condition }}</div>
              <div class="mono small muted">{{ b.code }}</div>
            </div>
          </div>

          <div class="callout callout-info">
            <b>本次归因</b>
            <span>{{ flow.status_decision.explanation }}</span>
          </div>

          <div class="kv-inline">
            <div>
              <span class="k">plan 里有 is_fallback 键</span>
              <span class="mono">{{ flow.status_decision.is_fallback_key_present }}</span>
            </div>
            <div>
              <span class="k">is_fallback 的值</span>
              <span class="mono">{{ String(flow.status_decision.is_fallback_value) }}</span>
            </div>
            <div>
              <span class="k">命中的分支</span>
              <span class="mono">{{ flow.status_decision.taken_branch }}</span>
            </div>
          </div>

          <div class="callout callout-warn">
            <b>is_fallback 是什么？</b>
            <span>
              它是 <code>plan</code> 字典里的一个键，全项目<strong>只有一个地方会写它</strong>：
              <code>planner_response.py:98-104</code> 的通用备用方案构造器，
              而那个构造器只在 <strong>LLM 规划输出解析失败</strong>时被调用。
            </span>
            <div class="muted">
              言下之意：<code>is_fallback=True</code> 只代表"模型输出没法解析"，
              并不代表"方案质量不合格"；反过来说，方案质量不合格时它也不会被设置。
            </div>
          </div>
        </section>

        <!-- ⑦ 结论 -->
        <section v-show="isVisible(6)" class="panel">
          <h2>⑦ 结论：这道题暴露了什么</h2>

          <div class="verdict-row">
            <div class="verdict-box" :class="flow.verdict.acceptance_passed ? 'tone-ok' : 'tone-bad'">
              <div class="s-k">验收</div>
              <div class="s-v">{{ flow.verdict.acceptance_passed ? '通过' : '未通过' }}</div>
            </div>
            <div class="verdict-box">
              <div class="s-k">失败门</div>
              <div class="s-v mono">{{ flow.verdict.acceptance_failures.join(', ') || '无' }}</div>
            </div>
            <div class="verdict-box">
              <div class="s-k">参与把关的门</div>
              <div class="s-v">{{ participatingGates.length }} / 7</div>
            </div>
          </div>

          <div v-if="flow.metrics_drift.detected" class="callout callout-warn">
            <b>口径漂移警告</b>
            <span>
              报告里存下来的验收结论与现在重算的结果<strong>不一致</strong>——
              说明这份报告是旧版 <code>metrics.py</code> 产出的。
              跨版本比较前必须重新跑一次。
            </span>
            <div class="mono small">
              报告存储：{{ jsonText(flow.metrics_drift.stored) }}<br />
              当前重算：{{ jsonText(flow.metrics_drift.recomputed) }}
            </div>
          </div>

          <ul class="finding-list">
            <li v-if="participatingGates.length <= 1">
              <b>题目强度不足：</b>
              7 道门里只有 {{ participatingGates.length }} 道参与把关
              （{{ participatingGates.map((g) => g.label).join('、') }}）。
              其余门的原始值虽然算了，但不影响结论——考虑补齐
              <code>max_budget</code> / <code>require_validator_pass</code> /
              <code>require_timeline_feasible</code>。
            </li>
            <li v-if="flow.signals.timeline_is_empty">
              <b>产出为空但被判成功：</b>
              时间轴是空列表、质检 passed=false，交付状态却是
              <code>{{ flow.run.status }}</code>——因为交付只看 <code>is_fallback</code>。
            </li>
            <li v-else-if="flow.signals.quality_passed === false">
              <b>质检未通过但状态正常：</b>
              质检报了 {{ flow.signals.quality_error_count }} 个 error，
              状态仍是 <code>{{ flow.run.status }}</code>。
            </li>
            <li v-if="!flow.status_decision.is_fallback_key_present">
              <b>降级信号缺失：</b>
              plan 里根本没有 <code>is_fallback</code> 键。
              如果这道题的期望是 <code>degraded</code>，那问题不在用例，而在产出方案的代码
              没有给降级路径接上这个字段。
            </li>
            <li v-if="flow.signals.place_nodes_uncertain > 0">
              <b>需求匹配不确定：</b>
              {{ flow.signals.place_nodes_uncertain }} 个节点是
              <code>requirement_match_status=uncertain</code>。
              质检只把它记成 warning，而 warning 又不会触发修复。
            </li>
            <li v-if="flow.signals.place_node_count > 0 && flow.signals.place_nodes_locked === 0">
              <b>落地全部失败：</b>
              {{ flow.signals.place_node_count }} 个非交通节点一个都没绑定到真实 POI。
            </li>
          </ul>
        </section>

        <!-- ⑧ 全景 -->
        <section v-show="isVisible(7)" class="panel">
          <h2>⑧ 全景：一次评测从命令到报告</h2>
          <p class="lead">
            前面七步是这一道题；这一步把它放回整体。每个环节都标注代码位置与<strong>最容易误解的点</strong>。
          </p>
          <div class="pipeline">
            <div v-for="(p, i) in PIPELINE" :key="i" class="pipe-step">
              <div class="pipe-head">
                <span class="pipe-idx">{{ i + 1 }}</span>
                <b>{{ p.step }}</b>
                <span class="mono small muted">{{ p.code }}</span>
              </div>
              <p class="pipe-what">{{ p.what }}</p>
              <div class="pipe-io">
                <span class="io-tag">输入</span><span class="mono small">{{ p.input }}</span>
                <span class="io-arrow">→</span>
                <span class="io-tag">输出</span><span class="mono small">{{ p.output }}</span>
              </div>
              <div class="pipe-pitfall">
                <b>最容易误解：</b>{{ p.pitfall }}
              </div>
            </div>
          </div>
        </section>
      </template>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 评测流程解剖（教学面）。
 *
 * 与 /eval_result 的分工：
 *   /eval_result 看「一批报告的整体数字」，数据经过隐私投影；
 *   本页看「一道题怎么被判定」，保留完整 plan，用于理解机制。
 *
 * 八步按「从具体到抽象」排列，前四步是具体产出，第五步起是规则本身。
 */
import { computed, onMounted, ref } from 'vue'
import {
  getCaseFlow,
  getEvalReport,
  getEvalViewerCapability,
  listEvalReports,
} from '@/services/api'
import type { EvalFlowGate, EvalFlowResponse, EvalReportSummary } from '@/types'

const STAGES = [
  { id: 'case', title: '题目', hint: '用例声明了什么' },
  { id: 'fixture', title: '冻结外部世界', hint: '固定了哪些工具响应' },
  { id: 'run', title: '跑一次', hint: '执行与耗时构成' },
  { id: 'plan', title: '系统产出了什么', hint: '真实方案' },
  { id: 'gates', title: '尺子逐门打分', hint: '7 道门' },
  { id: 'status', title: '状态怎么定', hint: 'success / degraded / error' },
  { id: 'verdict', title: '结论', hint: '暴露了什么' },
  { id: 'pipeline', title: '全景', hint: '从命令到报告' },
]

const PIPELINE = [
  {
    step: '敲命令',
    code: 'backend/run_evals.py:101-121',
    what: '解析参数，载入用例集与 fixture bundle。',
    input: '--profile smoke --mode all',
    output: 'EvalSuite + FixtureBundle',
    pitfall:
      'suite_id 是冻结的历史标识（smart_horse_p1_1b_baseline_v2 来自 P1.1b 批次），改名会让新旧报告无法对比。',
  },
  {
    step: '选题',
    code: 'evaluation/runner.py:56-149',
    what: '按 profile 过滤用例（smoke = 带 smoke 标签的 10 条），按 mode 展开成待跑列表。',
    input: 'EvalSuite',
    output: '(case, mode) 待执行列表',
    pitfall: 'profile 不会被写进报告，所以只能由用例标签反推——报告里的 profile 是推导值。',
  },
  {
    step: '冻结外部世界',
    code: 'evaluation/replay.py:212-254',
    what: '猴子补丁替换高德服务、记忆服务、真实性 Skill 与两条上下文采集路径。',
    input: 'FixtureBundle',
    output: '确定性 provider',
    pitfall:
      '未命中固定响应会抛 ReplayMissError 并记为该 run 的 error，不会静默算成低分——这是刻意的严格性。',
  },
  {
    step: '跑真实规划',
    code: 'agents/planner_harness.py:22-61',
    what: '走真实 Planner（真实 LLM 调用），由 Harness 决定终态。',
    input: 'request',
    output: 'plan + status',
    pitfall: '状态只看异常、取消与 is_fallback 三项，质检结果完全不参与。',
  },
  {
    step: '尺子打分',
    code: 'evaluation/metrics.py:94-151',
    what: 'evaluate_plan 逐门计算，acceptance_failures 只收"计入验收"的门。',
    input: 'case + plan + status',
    output: 'metrics + acceptance',
    pitfall:
      'timeline_feasibility 与 validator 是可选门，用例未声明 require_* 时自动豁免（算作 True）。',
  },
  {
    step: '聚合与报告',
    code: 'evaluation/metrics.py:167-293 + runner.py:151-294',
    what: '按 mode / tag 聚合，算稳定性，写 JSON + Markdown。',
    input: '每次运行的结果',
    output: '报告（JSON / Markdown）',
    pitfall:
      'token 与成本恒为 null（模型客户端不上报 usage）；observed_retry_count 恒为 0（工具层没有重试循环）。这两个是假信号。',
  },
]

/** 本页面要求的教学链路结构版本；与后端 eval_report_store.FLOW_SCHEMA_VERSION 对应 */
const FLOW_SCHEMA_VERSION = 'eval-flow-v2'

const loading = ref(false)
const capabilityChecked = ref(false)
const capabilityEnabled = ref(false)
const tokenRequired = ref(false)
const errorMessage = ref('')
const token = ref('')
const tokenDraft = ref('')

const reports = ref<EvalReportSummary[]>([])
const selectedReport = ref('')
const combos = ref<Array<{ case_id: string; mode: string }>>([])
const selectedCase = ref('')
const selectedMode = ref('')
const flow = ref<EvalFlowResponse | null>(null)

const stage = ref(0)
const expandAll = ref(false)

function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${(value / 1000).toFixed(1)}s`
}

function jsonText(value: unknown): string {
  if (value === null || value === undefined) return '—'
  try {
    return JSON.stringify(value, null, 0)
  } catch {
    return String(value)
  }
}

function stateMark(state: string): string {
  return state === 'ok' ? '✓' : state === 'fail' ? '✗' : state === 'waived' ? '△' : '–'
}

function statusTone(status: string): string {
  if (status === 'success') return 'tone-ok'
  if (status === 'degraded') return 'tone-warn'
  if (status === 'error') return 'tone-bad'
  return 'tone-na'
}

function goStage(index: number): void {
  stage.value = Math.max(0, Math.min(STAGES.length - 1, index))
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

function isVisible(index: number): boolean {
  return expandAll.value || stage.value === index
}

/**
 * 参与本次验收判定的门。
 * 参与 = 通过或失败；豁免与未要求都**不**参与。
 * 注意：不要用"失败的门"来回答"有几道门在把关"——那是两回事。
 */
const participatingGates = computed<EvalFlowGate[]>(() =>
  (flow.value?.gates || []).filter((gate) => gate.participates_in_acceptance)
)

/** 不参与验收的门（豁免或未要求） */
const waivedGates = computed<EvalFlowGate[]>(() =>
  (flow.value?.gates || []).filter((gate) => !gate.participates_in_acceptance)
)

/**
 * 用例自己声明的环境类标签。
 * 结论必须来自用例声明，不能从 fixture 数据反推——
 * 例如 agent 模式下结构化候选天然为 0，那是链路形态差异，不是"候选为空"。
 */
const environmentTags = computed<string[]>(() =>
  (flow.value?.case.tags || []).filter((tag) => tag.startsWith('environment:'))
)

const emptyCandidatesTagged = computed(() =>
  environmentTags.value.includes('environment:empty_candidates')
)

/**
 * 后端是否比本页面旧。
 * 两侧都在演进，字段改名会让页面渲染出错——检测到版本不一致时
 * 明确提示"重启后端"，而不是硬渲染出错误结论。
 */
const shapeMismatch = computed(
  () => !!flow.value && flow.value.flow_schema_version !== FLOW_SCHEMA_VERSION
)

const EXPECTED_MEANINGS: Record<string, { meaning: string; strong?: boolean }> = {
  expected_status: {
    meaning:
      '期望的运行状态。判定是 status == 该值（严格相等）。三取值为 success / degraded / error。',
  },
  required_keywords: {
    meaning:
      '要求出现在 plan JSON 里的关键词，整份 JSON 子串匹配、不区分大小写。空数组 = 不要求（验收时天然为真）。',
  },
  required_activity_types: {
    meaning:
      '要求 timeline 出现的活动类型，精确集合成员判定。空数组 = 不要求。',
  },
  max_budget: {
    meaning:
      '预算上限。null = 不检查预算——无论方案花多少钱都不会因此失败。',
    strong: true,
  },
  min_grounded_poi_ratio: {
    meaning:
      '非交通节点中"坐标可解析"的比例下限。0.0 = 不检查（连空方案也算通过）。',
    strong: true,
  },
  require_timeline_feasible: {
    meaning:
      '是否把"时间轴可行"计入验收。false = 该门被豁免（原始值仍会计算并显示）。',
    strong: true,
  },
  require_validator_pass: {
    meaning:
      '是否把"质检通过"计入验收。false = 该门被豁免（原始值仍会计算并显示）。',
    strong: true,
  },
}

const expectedRows = computed(() => {
  const expected = (flow.value?.case.expected || {}) as Record<string, unknown>
  return Object.keys(expected).map((field) => {
    const value = expected[field]
    const meta = EXPECTED_MEANINGS[field]
    return {
      field,
      value: Array.isArray(value)
        ? value.length
          ? `[${value.join(', ')}]`
          : '[]'
        : String(value),
      meaning: meta?.meaning || '（未登记的期望字段）',
      strong: Boolean(meta?.strong),
    }
  })
})

const timeline = computed<any[]>(() => {
  const value = flow.value?.plan?.timeline
  return Array.isArray(value) ? value : []
})

const planBudget = computed<Record<string, unknown>>(() => {
  const value = flow.value?.plan?.budget
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
})

const qualityIssues = computed<any[]>(() => {
  const value = flow.value?.plan?.quality_report?.issues
  return Array.isArray(value) ? value : []
})

const llmRows = computed(() => {
  const components = flow.value?.run.observability.llm?.components || {}
  const entries = Object.entries(components).map(([name, info]: [string, any]) => ({
    name,
    calls: info.call_count ?? 0,
    duration: info.duration_ms ?? 0,
  }))
  entries.sort((a, b) => b.duration - a.duration)
  const max = Math.max(...entries.map((e) => e.duration), 1)
  return entries.map((e) => ({ ...e, width: Math.round((e.duration / max) * 160) }))
})

const llmShare = computed<number | null>(() => {
  const total = flow.value?.run.duration_ms
  const llm = flow.value?.run.observability.llm?.duration_ms
  if (!total || llm === null || llm === undefined) return null
  return llm / total
})

const caseOptions = computed(() => {
  const seen: string[] = []
  for (const combo of combos.value) {
    if (!seen.includes(combo.case_id)) seen.push(combo.case_id)
  }
  return seen
})

const modeOptions = computed(() => {
  const modes: string[] = []
  for (const combo of combos.value) {
    if (combo.case_id === selectedCase.value && !modes.includes(combo.mode)) {
      modes.push(combo.mode)
    }
  }
  return modes
})

async function onReportChange(): Promise<void> {
  flow.value = null
  await loadCombos()
  await loadFlow()
}

function onComboChange(): void {
  if (!modeOptions.value.includes(selectedMode.value)) {
    selectedMode.value = modeOptions.value[0] || ''
  }
  void loadFlow()
}

async function loadCombos(): Promise<void> {
  if (!selectedReport.value) return
  const detail = await getEvalReport(token.value, selectedReport.value)
  combos.value = (detail.data.results || []).map((run) => ({
    case_id: String(run.case_id),
    mode: String(run.mode),
  }))
  if (!combos.value.length) {
    selectedCase.value = ''
    selectedMode.value = ''
    return
  }
  // 优先打开最能说明问题的那道题：未通过 + 时间轴为空的排前面
  const preferred =
    combos.value.find((c) => c.case_id === 'empty_general_sh') || combos.value[0]
  selectedCase.value = preferred.case_id
  selectedMode.value = preferred.mode
}

async function loadFlow(): Promise<void> {
  if (!selectedReport.value || !selectedCase.value || !selectedMode.value) return
  loading.value = true
  errorMessage.value = ''
  try {
    flow.value = await getCaseFlow(
      token.value,
      selectedReport.value,
      selectedCase.value,
      selectedMode.value
    )
    stage.value = 0
  } catch (error: any) {
    flow.value = null
    errorMessage.value = `读取用例链路失败：${error?.message || error}`
    if (error?.status === 403) {
      errorMessage.value += '（令牌无效，请到评测概览页清除后重新输入）'
    }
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
      const listed = await listEvalReports(token.value)
      reports.value = listed.reports || []
      if (reports.value.length && !reports.value.some((r) => r.name === selectedReport.value)) {
        selectedReport.value = reports.value[0].name
      }
      if (selectedReport.value) {
        await loadCombos()
        await loadFlow()
      }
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
.flow-page {
  min-height: 100vh;
  background: #f1f5f9;
  padding: 24px;
  color: #0f172a;
}

.flow-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.flow-header h1 {
  font-size: 22px;
  font-weight: 700;
}

.subtitle {
  color: #64748b;
  font-size: 13px;
  margin-top: 4px;
  max-width: 900px;
  line-height: 1.7;
}

.warn-line {
  color: #b45309;
  font-size: 12.5px;
  margin-top: 6px;
  max-width: 900px;
  line-height: 1.7;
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

.panel h2 {
  font-size: 16px;
  font-weight: 700;
  margin-bottom: 8px;
}

.panel h3 {
  font-size: 13.5px;
  font-weight: 700;
  color: #334155;
  margin: 18px 0 8px;
}

.lead {
  font-size: 13px;
  color: #475569;
  line-height: 1.75;
  margin-bottom: 10px;
}

.notice pre {
  background: #0f172a;
  color: #e2e8f0;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
  overflow-x: auto;
}

code {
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
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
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

.picker-row {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  align-items: flex-end;
}

.picker-row label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #64748b;
}

.picker-row select {
  padding: 7px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  font-size: 13px;
  background: #fff;
  min-width: 190px;
}

.picker-hint {
  margin-top: 10px;
  font-size: 12px;
  line-height: 1.7;
}

.run-summary {
  display: flex;
  gap: 22px;
  flex-wrap: wrap;
  padding: 12px 16px;
}

.rs-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rs-k {
  font-size: 11.5px;
  color: #94a3b8;
}

.rs-v {
  font-size: 13px;
  font-weight: 600;
}

.stage-rail {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
  margin-bottom: 12px;
}

.rail-item {
  display: flex;
  align-items: center;
  gap: 8px;
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 7px 12px;
  cursor: pointer;
  text-align: left;
}

.rail-item.on {
  border-color: #2563eb;
  background: #eff6ff;
}

.rail-item.done {
  border-color: #bbf7d0;
}

.rail-idx {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: #e2e8f0;
  color: #475569;
  font-size: 11.5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  flex-shrink: 0;
}

.rail-item.on .rail-idx {
  background: #2563eb;
  color: #fff;
}

.rail-text {
  display: flex;
  flex-direction: column;
}

.rail-text b {
  font-size: 12.5px;
}

.rail-text em {
  font-size: 11px;
  color: #94a3b8;
  font-style: normal;
}

.expand-toggle {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: #64748b;
  margin-left: auto;
}

.stage-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.chips {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

.chip {
  background: #eef2f7;
  color: #475569;
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 11.5px;
}

.table-wrap {
  overflow-x: auto;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

table.tight {
  font-size: 12px;
}

th,
td {
  padding: 6px 9px;
  text-align: left;
  border-bottom: 1px solid #eef2f7;
  vertical-align: top;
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

td.k {
  color: #94a3b8;
  width: 190px;
}

td.val {
  width: 190px;
}

td.small,
.mono.small {
  font-size: 11.5px;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.muted {
  color: #64748b;
  font-size: 12.5px;
}

.strong-note {
  background: #fffbeb;
}

.callout {
  border-radius: 10px;
  padding: 12px 14px;
  margin: 12px 0;
  font-size: 12.5px;
  line-height: 1.75;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.callout-info {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
}

.callout-warn {
  background: #fffbeb;
  border: 1px solid #fcd34d;
}

.kv-inline {
  display: flex;
  gap: 20px;
  flex-wrap: wrap;
}

.kv-inline > div {
  display: flex;
  gap: 8px;
  font-size: 12.5px;
  border-bottom: 1px dashed #eef2f7;
  padding: 3px 0;
}

.kv-inline .k {
  color: #94a3b8;
  min-width: 110px;
}

.two-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 12px;
  margin-top: 8px;
}

.mini-card {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  padding: 10px 12px;
}

.mini-title {
  font-size: 12px;
  color: #64748b;
  font-weight: 600;
  margin-bottom: 6px;
}

.cand-group {
  margin-bottom: 12px;
}

.cand-head {
  font-size: 12.5px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 5px;
}

.signal-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 10px;
  margin-bottom: 6px;
}

.signal,
.verdict-box {
  border-radius: 10px;
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
}

.signal .s-k,
.verdict-box .s-k {
  font-size: 11.5px;
  color: #64748b;
  margin-bottom: 3px;
}

.signal .s-v,
.verdict-box .s-v {
  font-size: 17px;
  font-weight: 700;
}

.verdict-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}

.issue-list {
  list-style: none;
  padding: 0;
  margin: 0;
  font-size: 12.5px;
}

.issue-list li {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  padding: 5px 0;
  border-bottom: 1px solid #eef2f7;
}

.pill {
  border-radius: 999px;
  padding: 1px 9px;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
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

.tone-na {
  background: #eef2f7;
  color: #64748b;
}

.legend {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: #475569;
  margin-bottom: 12px;
}

.g-ok {
  color: #15803d;
}

.g-bad {
  color: #b91c1c;
}

.g-waived {
  color: #b45309;
}

.g-none {
  color: #94a3b8;
}

.gate-card {
  border: 1px solid #e2e8f0;
  border-left-width: 4px;
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 10px;
}

.gate-ok {
  border-left-color: #22c55e;
}

.gate-fail {
  border-left-color: #ef4444;
}

.gate-waived {
  border-left-color: #f59e0b;
}

.gate-none {
  border-left-color: #cbd5e1;
}

.gate-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13.5px;
}

.gate-mark {
  font-size: 16px;
  font-weight: 700;
  width: 18px;
  text-align: center;
}

.gate-rule {
  font-size: 11.5px;
  color: #64748b;
  margin: 6px 0;
  line-height: 1.6;
}

.gate-note {
  font-size: 12px;
  color: #b45309;
  margin-bottom: 6px;
}

.gate-body {
  margin-top: 8px;
}

.kw-block {
  margin-bottom: 10px;
}

.kw-head {
  font-size: 12.5px;
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 5px;
}

.branches {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}

.branch {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 10px 12px;
  opacity: 0.6;
}

.branch-taken {
  opacity: 1;
  border-color: #2563eb;
  background: #eff6ff;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.12);
}

.branch-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}

.taken-tag {
  font-size: 11.5px;
  color: #1d4ed8;
  font-weight: 700;
}

.branch-cond {
  font-size: 12.5px;
  margin-bottom: 4px;
}

.finding-list {
  font-size: 12.5px;
  line-height: 1.8;
  padding-left: 20px;
  color: #334155;
}

.pipeline {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pipe-step {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 14px;
}

.pipe-head {
  display: flex;
  align-items: center;
  gap: 9px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

.pipe-idx {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: #2563eb;
  color: #fff;
  font-size: 11.5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
}

.pipe-what {
  font-size: 12.5px;
  color: #475569;
  margin-bottom: 6px;
}

.pipe-io {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

.io-tag {
  background: #eef2f7;
  color: #64748b;
  border-radius: 5px;
  padding: 1px 7px;
  font-size: 11px;
}

.io-arrow {
  color: #94a3b8;
}

.pipe-pitfall {
  font-size: 12.5px;
  color: #b45309;
  background: #fffbeb;
  border-radius: 8px;
  padding: 8px 10px;
  line-height: 1.7;
}

.bar {
  width: 170px;
}

.bar-fill {
  display: block;
  height: 12px;
  background: #2563eb;
  border-radius: 3px;
  min-width: 2px;
}

.error-text {
  color: #b91c1c;
  font-size: 12.5px;
}
</style>
