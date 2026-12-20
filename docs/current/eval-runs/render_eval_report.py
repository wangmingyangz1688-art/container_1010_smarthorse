#!/usr/bin/env python3
"""把 run_evals.py 的 JSON 报告渲染成一个自包含的 HTML 看板。

用法:
    backend/.venv/bin/python docs/current/eval-runs/render_eval_report.py docs/current/eval-runs/smoke-01.json

产出同目录同名 .html —— 单文件、零外部依赖（不联网、不引 CDN），
直接用浏览器打开即可。

设计原则:
1. 只展示报告里真实存在的字段，缺失字段显式标 "—"，不猜、不补。
2. 把"字段在但取不到值"的指标（token / 成本 / 重试 / usage 覆盖率）
   单独放进一个警示面板，避免被误读成 0 就是好。
3. 通过矩阵是核心视图：行 = case × 模式，列 = 7 道验收门。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from html import escape

GATES = [
    ("expected_status", "期望状态"),
    ("keywords", "关键词"),
    ("activity_types", "活动类型"),
    ("budget", "预算"),
    ("grounding", "POI落地"),
    ("timeline", "时间轴"),
    ("validator", "Validator"),
]

NULL_FIELDS = [
    ("token_count", "token 用量", "LLM 客户端不上报 usage，恒为 null"),
    ("estimated_cost", "成本估算", "同上，恒为 null"),
    ("observed_retry_count", "观测到的重试次数", "工具层无重试循环，唯一写入源硬编码 0"),
    ("usage_coverage", "usage 覆盖率", "恒为 0（campus 模型未返回 usage）"),
]


def _all_true(d) -> bool | None:
    if not isinstance(d, dict) or not d:
        return None
    return all(bool(v) for v in d.values())


def build_dataset(report: dict) -> dict:
    runs = []
    for r in report.get("results", []):
        m = r.get("metrics") or {}
        obs = r.get("observability") or {}
        llm = obs.get("llm") or {}
        node = obs.get("node") or {}
        cs = r.get("constraint_shadow") or {}
        replay = r.get("replay") or {}
        runs.append({
            "case_id": r.get("case_id"),
            "mode": r.get("mode"),
            "status": r.get("status"),
            "duration_ms": r.get("duration_ms"),
            "tags": r.get("case_tags") or [],
            "acceptance_passed": m.get("acceptance_passed"),
            "acceptance_failures": m.get("acceptance_failures") or [],
            "gates": {
                "expected_status": m.get("expected_status_passed"),
                "keywords": _all_true(m.get("keyword_hits")),
                "activity_types": _all_true(m.get("activity_type_hits")),
                "budget": m.get("budget_passed"),
                "grounding": m.get("grounding_passed"),
                "timeline": m.get("timeline_feasible"),
                "validator": m.get("validator_passed"),
            },
            "keyword_hits": m.get("keyword_hits") or {},
            "activity_type_hits": m.get("activity_type_hits") or {},
            "budget_total": m.get("budget_total"),
            "grounded_poi_ratio": m.get("grounded_poi_ratio"),
            "validator_score": m.get("validator_score"),
            "token_count": m.get("token_count"),
            "estimated_cost": m.get("estimated_cost"),
            "node_calls": node.get("call_count"),
            "llm_calls": llm.get("call_count"),
            "llm_errors": llm.get("error_count"),
            "llm_components": {k: v.get("duration_ms")
                               for k, v in (llm.get("components") or {}).items()},
            "usage_coverage": llm.get("usage_coverage"),
            "observed_retry_count": obs.get("observed_retry_count"),
            "replay_misses": len(replay.get("misses") or []),
            "replay_fixture": replay.get("fixture_id"),
            "discarded_memory_writes": replay.get("discarded_memory_writes"),
            "shadow": {k: v for k, v in cs.items()
                       if not isinstance(v, (dict, list))},
        })

    return {
        "meta": {
            "suite_id": report.get("suite_id"),
            "generated_at": report.get("generated_at"),
            "schema_version": report.get("schema_version"),
            "run_count": len(runs),
        },
        "runs": runs,
        "aggregates": report.get("aggregates") or {},
        "case_stability": report.get("case_stability") or {},
        "limitations": report.get("limitations") or [],
    }


HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>评测报告 · __SUITE__</title>
<style>
  :root{
    --bg:#0f1115; --panel:#171a21; --panel2:#1d2129; --line:#2a2f3a;
    --fg:#e6e9ef; --dim:#98a1b3; --ok:#2ea043; --bad:#d1332e; --warn:#c69026;
    --unknown:#4a5060; --accent:#3d7bff;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--fg);
    font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans CJK SC","Microsoft YaHei",sans-serif}
  .wrap{max-width:1400px;margin:0 auto;padding:28px 20px 80px}
  h1{font-size:22px;margin:0 0 4px}
  h2{font-size:16px;margin:34px 0 12px;padding-bottom:8px;border-bottom:1px solid var(--line)}
  h3{font-size:14px;margin:20px 0 8px;color:var(--dim);font-weight:600}
  .sub{color:var(--dim);font-size:13px;margin-bottom:22px}
  code{background:var(--panel2);padding:1px 6px;border-radius:4px;font-size:12.5px}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:16px 0}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
  .card .k{color:var(--dim);font-size:12px;margin-bottom:6px}
  .card .v{font-size:24px;font-weight:650;letter-spacing:-.5px}
  .card .n{color:var(--dim);font-size:11.5px;margin-top:4px}
  table{width:100%;border-collapse:collapse;background:var(--panel);
    border:1px solid var(--line);border-radius:10px;overflow:hidden;font-size:13px}
  th,td{padding:8px 10px;text-align:left;border-bottom:1px solid var(--line)}
  th{background:var(--panel2);color:var(--dim);font-weight:600;font-size:12px;
    position:sticky;top:0;z-index:2}
  tr:last-child td{border-bottom:none}
  td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
  .pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11.5px;font-weight:600}
  .p-ok{background:rgba(46,160,67,.16);color:#4ac463}
  .p-bad{background:rgba(209,51,46,.16);color:#e8635e}
  .p-warn{background:rgba(198,144,38,.16);color:#dfae4b}
  .p-na{background:rgba(120,128,145,.14);color:var(--dim)}
  .cell{width:34px;text-align:center;font-weight:700}
  .g-ok{background:rgba(46,160,67,.20);color:#5ad274}
  .g-bad{background:rgba(209,51,46,.22);color:#f0736e}
  .g-na{background:rgba(120,128,145,.10);color:#6b7280}
  .barcell{width:150px}
  .bar{height:14px;border-radius:3px;background:var(--accent);min-width:2px;display:block}
  .bar.agent{background:#a86bff}
  .muted{color:var(--dim)}
  .warnpanel{background:rgba(198,144,38,.08);border:1px solid rgba(198,144,38,.32);
    border-radius:10px;padding:14px 16px;margin:12px 0}
  .warnpanel h3{margin-top:0;color:#dfae4b}
  .warnpanel table{background:transparent;border:none}
  .warnpanel th,.warnpanel td{border-color:rgba(198,144,38,.2)}
  .legend{display:flex;gap:16px;flex-wrap:wrap;color:var(--dim);font-size:12.5px;margin:8px 0 14px}
  .legend span{display:flex;align-items:center;gap:6px}
  .sw{width:12px;height:12px;border-radius:3px;display:inline-block}
  .filters{display:flex;gap:8px;margin:14px 0}
  .filters button{background:var(--panel2);color:var(--fg);border:1px solid var(--line);
    padding:5px 14px;border-radius:7px;cursor:pointer;font-size:13px}
  .filters button.on{background:var(--accent);border-color:var(--accent);color:#fff}
  details{background:var(--panel);border:1px solid var(--line);border-radius:9px;
    padding:10px 14px;margin-bottom:8px}
  summary{cursor:pointer;font-weight:600}
  details .inner{padding:10px 0 4px;color:var(--dim)}
  details .inner b{color:var(--fg)}
  .kv{display:grid;grid-template-columns:150px 1fr;gap:2px 12px;font-size:12.5px}
  .kv div:nth-child(odd){color:var(--dim)}
  ul{margin:6px 0;padding-left:22px}
  li{margin:3px 0}
</style>
</head>
<body>
<div class="wrap">
  <h1>评测报告看板</h1>
  <div class="sub">
    suite <code>__SUITE__</code> · 生成于 __GENERATED__ · 共 __RUNCOUNT__ 次运行 · schema v__SCHEMA__
  </div>

  <div id="kpis" class="cards"></div>

  <h2>通过矩阵（核心视图）</h2>
  <div class="legend">
    <span><i class="sw g-ok"></i>通过</span>
    <span><i class="sw g-bad"></i>未通过</span>
    <span><i class="sw g-na"></i>不适用 / 无数据</span>
    <span class="muted">行 = case × 模式，列 = 7 道验收门（按判定顺序）</span>
  </div>
  <div class="filters">
    <button data-f="all" class="on">全部</button>
    <button data-f="fast">fast</button>
    <button data-f="agent">agent</button>
    <button data-f="fail">只看未通过</button>
  </div>
  <div id="matrix"></div>

  <h2>指标通过率（fast vs agent）</h2>
  <div id="rates"></div>

  <h2>单次运行耗时</h2>
  <div id="latency"></div>

  <h2>验收失败原因</h2>
  <div id="failures"></div>

  <h2>取不到值的指标（不要当成 0）</h2>
  <div class="warnpanel">
    <h3>这些字段"存在"但恒为空或恒为 0，不是"表现良好"</h3>
    <div id="nullfields"></div>
  </div>

  <h2>约束影子（诊断旁路，不影响验收）</h2>
  <div id="shadow"></div>

  <h2>重复稳定性</h2>
  <div id="stability"></div>

  <h2>逐次运行明细</h2>
  <div id="details"></div>

  <h2>报告自述的局限（来自 JSON 的 limitations 字段）</h2>
  <div id="limits"></div>

  <h2>扩展性视图（按 tag 切片）</h2>
  <div id="tagslices"></div>
</div>

<script>
const DATA = __DATA__;
const GATES = __GATES__;
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const pct = (v) => (v === null || v === undefined) ? "—" : (v*100).toFixed(1) + "%";
const ms  = (v) => (v === null || v === undefined) ? "—" : (v/1000).toFixed(1) + "s";

/* ---------- KPI ---------- */
(function(){
  const agg = DATA.aggregates || {};
  const modes = Object.keys(agg);
  let html = "";
  for (const mode of modes) {
    const a = agg[mode] || {};
    html += `<div class="card"><div class="k">${esc(mode)} · 验收通过率</div>
      <div class="v">${pct(a.acceptance_rate)}</div>
      <div class="n">${a.run_count ?? "?"} 次运行 · success ${pct(a.success_rate)}</div></div>`;
    html += `<div class="card"><div class="k">${esc(mode)} · P50 / P95 耗时</div>
      <div class="v">${ms(a.p50_latency_ms)}</div>
      <div class="n">P95 ${ms(a.p95_latency_ms)}</div></div>`;
  }
  html += `<div class="card"><div class="k">总运行次数</div>
    <div class="v">${DATA.meta.run_count}</div>
    <div class="n">${modes.length} 种模式</div></div>`;
  $("kpis").innerHTML = html;
})();

/* ---------- 通过矩阵 ---------- */
function matrixRows(){
  const runs = DATA.runs || [];
  const byCase = {};
  for (const r of runs) (byCase[r.case_id] ||= []).push(r);
  let rows = [];
  for (const [cid, rs] of Object.entries(byCase)){
    rs.sort((a,b)=> (a.mode==="fast"?0:1)-(b.mode==="fast"?0:1));
    for (const r of rs) rows.push(r);
  }
  return rows;
}
let MATRIX_ROWS = matrixRows();
function renderMatrix(filter){
  const rows = MATRIX_ROWS.filter(r =>
    filter === "all" ? true :
    filter === "fail" ? !r.acceptance_passed :
    r.mode === filter);
  let h = `<table><thead><tr><th>case</th><th>模式</th>`;
  for (const [, label] of GATES) h += `<th class="cell">${esc(label)}</th>`;
  h += `<th>状态</th><th>验收</th><th class="num">耗时</th><th>失败原因</th></tr></thead><tbody>`;
  for (const r of rows){
    h += `<tr><td><code>${esc(r.case_id)}</code></td><td>${esc(r.mode)}</td>`;
    for (const [key] of GATES){
      const v = r.gates[key];
      const cls = v === true ? "g-ok" : (v === false ? "g-bad" : "g-na");
      const txt = v === true ? "✓" : (v === false ? "✗" : "—");
      h += `<td class="cell ${cls}">${txt}</td>`;
    }
    const ap = r.acceptance_passed
      ? '<span class="pill p-ok">通过</span>'
      : '<span class="pill p-bad">未通过</span>';
    h += `<td>${esc(r.status)}</td><td>${ap}</td>
      <td class="num">${ms(r.duration_ms)}</td>
      <td class="muted">${esc((r.acceptance_failures||[]).join(", ") || "—")}</td></tr>`;
  }
  h += "</tbody></table>";
  $("matrix").innerHTML = h;
}
renderMatrix("all");
document.querySelectorAll(".filters button").forEach(b=>{
  b.onclick = () => {
    document.querySelectorAll(".filters button").forEach(x=>x.classList.remove("on"));
    b.classList.add("on");
    renderMatrix(b.dataset.f);
  };
});

/* ---------- 指标通过率 ---------- */
(function(){
  const agg = DATA.aggregates || {};
  const modes = Object.keys(agg);
  const keys = [
    ["expected_status_rate","期望状态"],["hard_constraint_rate","硬约束"],
    ["budget_pass_rate","预算"],["grounding_pass_rate","POI落地"],
    ["timeline_feasible_rate","时间轴"],["validator_pass_rate","Validator"],
    ["acceptance_rate","总验收"]
  ];
  let h = `<table><thead><tr><th>指标</th>`;
  for (const m of modes) h += `<th class="num">${esc(m)}</th>`;
  h += `</tr></thead><tbody>`;
  for (const [k,label] of keys){
    h += `<tr><td>${esc(label)} <span class="muted"><code>${k}</code></span></td>`;
    for (const m of modes){
      const v = (agg[m]||{})[k];
      const cls = v === null || v === undefined ? "p-na" : (v >= 0.999 ? "p-ok" : (v < 0.9 ? "p-bad" : "p-warn"));
      h += `<td class="num"><span class="pill ${cls}">${pct(v)}</span></td>`;
    }
    h += "</tr>";
  }
  h += "</tbody></table>";
  $("rates").innerHTML = h;
})();

/* ---------- 耗时 ---------- */
(function(){
  const runs = DATA.runs || [];
  const max = Math.max(...runs.map(r=>r.duration_ms||0), 1);
  let h = `<table><thead><tr><th>case</th><th>模式</th><th class="barcell">耗时</th>
    <th class="num">ms</th><th class="num">LLM 调用</th><th>最慢的 LLM 组件</th></tr></thead><tbody>`;
  for (const r of runs){
    const comps = Object.entries(r.llm_components||{}).sort((a,b)=>b[1]-a[1]);
    const top = comps.length ? `${comps[0][0]} <span class="muted">${ms(comps[0][1])}</span>` : "—";
    const w = Math.round((r.duration_ms||0)/max*140);
    h += `<tr><td><code>${esc(r.case_id)}</code></td><td>${esc(r.mode)}</td>
      <td class="barcell"><span class="bar ${r.mode==="agent"?"agent":""}" style="width:${w}px"></span></td>
      <td class="num">${Math.round(r.duration_ms||0)}</td>
      <td class="num">${r.llm_calls ?? "—"}</td><td>${top}</td></tr>`;
  }
  h += "</tbody></table>";
  $("latency").innerHTML = h;
})();

/* ---------- 失败原因 ---------- */
(function(){
  const agg = DATA.aggregates || {};
  let rows = [];
  for (const [mode,a] of Object.entries(agg)){
    for (const [reason,n] of Object.entries(a.acceptance_failure_counts||{})){
      if (n) rows.push([mode, reason, n]);
    }
  }
  if (!rows.length){ $("failures").innerHTML = '<div class="muted">本次没有验收失败。</div>'; return; }
  let h = `<table><thead><tr><th>模式</th><th>失败门</th><th class="num">次数</th></tr></thead><tbody>`;
  for (const [m,r,n] of rows) h += `<tr><td>${esc(m)}</td><td><code>${esc(r)}</code></td><td class="num">${n}</td></tr>`;
  h += "</tbody></table>";
  $("failures").innerHTML = h;
})();

/* ---------- 空值字段 ---------- */
(function(){
  const runs = DATA.runs || [];
  const agg = DATA.aggregates || {};
  const probe = runs[0] || {};
  const rows = [
    ["token_count", "token 用量", probe.token_count, "LLM 客户端不上报 usage → 恒为 null"],
    ["estimated_cost", "成本估算", probe.estimated_cost, "同上 → 恒为 null"],
    ["observed_retry_count", "观测到的重试", (agg.fast||{}).observed_retry_count, "工具层无重试循环，唯一写入源硬编码 0"],
    ["usage_coverage", "usage 覆盖率", probe.usage_coverage, "恒为 0 —— 不是「用量为零」，是「拿不到用量」"],
  ];
  let h = `<table><thead><tr><th>字段</th><th>含义</th><th>本次实测值</th><th>为什么</th></tr></thead><tbody>`;
  for (const [k,label,v,why] of rows){
    const shown = v === null || v === undefined ? "<span class='pill p-na'>null</span>" : `<code>${esc(v)}</code>`;
    h += `<tr><td><code>${esc(k)}</code></td><td>${esc(label)}</td><td>${shown}</td><td class="muted">${esc(why)}</td></tr>`;
  }
  h += "</tbody></table>";
  $("nullfields").innerHTML = h;
})();

/* ---------- 影子 ---------- */
(function(){
  const agg = DATA.aggregates || {};
  let h = `<table><thead><tr><th>模式</th><th class="num">上报</th><th class="num">已评估</th>
    <th class="num">跳过</th><th class="num">失败</th><th class="num">评估率</th>
    <th class="num">可行率</th><th class="num">可比重</th><th class="num">选择匹配率</th></tr></thead><tbody>`;
  for (const [mode,a] of Object.entries(agg)){
    const s = a.constraint_shadow || {};
    h += `<tr><td>${esc(mode)}</td>
      <td class="num">${s.reported_count ?? "—"}</td>
      <td class="num">${s.evaluated_count ?? "—"}</td>
      <td class="num">${s.skipped_count ?? "—"}</td>
      <td class="num">${s.failed_count ?? "—"}</td>
      <td class="num">${pct(s.evaluation_rate)}</td>
      <td class="num">${pct(s.feasible_rate)}</td>
      <td class="num">${s.comparable_count ?? "—"}</td>
      <td class="num">${pct(s.selection_match_rate)}</td></tr>`;
  }
  h += "</tbody></table>";

  const CODE_LABELS = {
    policy_version_counts: "策略版本",
    violation_code_counts: "约束违反",
    mapping_issue_code_counts: "映射问题",
    selection_comparison_code_counts: "选择比较",
    catalog_attribution_code_counts: "目录归因",
    category_comparison_code_counts: "类别比较",
    reason_code_counts: "原因码",
  };
  for (const [mode, a] of Object.entries(agg)) {
    const s = a.constraint_shadow || {};
    let body = "";
    for (const [k, label] of Object.entries(CODE_LABELS)) {
      const items = Object.entries(s[k] || {}).filter(([, n]) => n);
      if (!items.length) continue;
      body += `<tr><td style="width:110px">${esc(label)}</td><td>${
        items.map(([code, n]) => `<code>${esc(code)}</code> ×${n}`).join("<br>")}</td></tr>`;
    }
    if (body) h += `<h3>${esc(mode)} · 影子码表</h3><table><tbody>${body}</tbody></table>`;
  }

  h += `<div class="muted" style="margin-top:8px">
    影子是<b>诊断旁路</b>：不参与验收、不影响生产选点。
    「选择匹配率」要求影子与生产选点的<b>有序元组完全一致</b>才计 1，而生产侧会收进所有带 <code>poi_id</code> 的节点，
    因此该指标<b>结构性偏低</b>——低不等于影子更差。</div>`;
  $("shadow").innerHTML = h;
})();

/* ---------- 稳定性 ---------- */
(function(){
  const cs = DATA.case_stability || {};
  let h = "";
  for (const [mode, s] of Object.entries(cs)){
    h += `<details open><summary>${esc(mode)}</summary><div class="inner"><div class="kv">`;
    for (const [k,v] of Object.entries(s||{})){
      if (v === null || typeof v === "object") continue;
      h += `<div>${esc(k)}</div><div>${esc(v)}</div>`;
    }
    h += `</div>`;
    for (const [k,label] of [["stability_status_counts","稳定性分级"],
                             ["evidence_state_counts","证据态分布"]]){
      const items = Object.entries((s||{})[k] || {}).filter(([,n]) => n);
      if (items.length){
        h += `<div style="margin-top:8px"><b>${esc(label)}</b>：${
          items.map(([code,n]) => `${esc(code)} ×${n}`).join("　")}</div>`;
      }
    }
    h += `</div></details>`;
  }
  h += `<div class="muted" style="margin-top:8px">
    稳定性分级需要 <b>--repetitions ≥ 2</b>；本次重复次数为 1，因此全部落到
    <code>INSUFFICIENT_REPETITIONS</code>，这是<b>数据不足</b>，不是「不稳定」。</div>`;
  $("stability").innerHTML = h;
})();

/* ---------- 明细 ---------- */
(function(){
  const runs = DATA.runs || [];
  let h = "";
  for (const r of runs){
    const badge = r.acceptance_passed
      ? '<span class="pill p-ok">通过</span>' : '<span class="pill p-bad">未通过</span>';
    h += `<details><summary>${esc(r.case_id)} · ${esc(r.mode)} ${badge}
      <span class="muted">${ms(r.duration_ms)}</span></summary><div class="inner">
      <div class="kv">
        <div>tags</div><div>${esc((r.tags||[]).join(", "))}</div>
        <div>运行状态</div><div>${esc(r.status)}</div>
        <div>失败门</div><div>${esc((r.acceptance_failures||[]).join(", ") || "无")}</div>
        <div>关键词命中</div><div>${esc(Object.entries(r.keyword_hits||{}).map(([k,v])=>k+(v?"✓":"✗")).join("  ") || "—")}</div>
        <div>活动类型</div><div>${esc(Object.entries(r.activity_type_hits||{}).map(([k,v])=>k+(v?"✓":"✗")).join("  ") || "—")}</div>
        <div>预算 / 落地率</div><div>${esc(r.budget_total ?? "—")} / ${pct(r.grounded_poi_ratio)}</div>
        <div>Validator 分</div><div>${esc(r.validator_score ?? "—")}</div>
        <div>节点 / LLM 调用</div><div>${esc(r.node_calls ?? "—")} / ${esc(r.llm_calls ?? "—")}（错误 ${esc(r.llm_errors ?? 0)}）</div>
        <div>LLM 组件耗时</div><div>${esc(Object.entries(r.llm_components||{}).map(([k,v])=>k+" "+ms(v)).join("　") || "—")}</div>
        <div>replay fixture</div><div>${esc(r.replay_fixture ?? "—")}（miss ${esc(r.replay_misses ?? 0)}，丢弃记忆写入 ${esc(r.discarded_memory_writes ?? "—")}）</div>
        <div>影子</div><div>${esc(Object.entries(r.shadow||{}).map(([k,v])=>k+"="+v).join("　") || "—")}</div>
      </div></div></details>`;
  }
  $("details").innerHTML = h;
})();

/* ---------- 局限 ---------- */
(function(){
  const ls = DATA.limitations || [];
  if (!ls.length){ $("limits").innerHTML = '<div class="muted">报告未附局限声明。</div>'; return; }
  $("limits").innerHTML = "<ul>" + ls.map(x=>`<li>${esc(x)}</li>`).join("") + "</ul>";
})();

/* ---------- tag 切片 ---------- */
(function(){
  const agg = DATA.aggregates || {};
  let rows = [];
  for (const [mode,a] of Object.entries(agg)){
    for (const [tag, s] of Object.entries(a.tag_slices||{})){
      rows.push([mode, tag, s.run_count, s.success_rate, s.acceptance_rate]);
    }
  }
  if (!rows.length){ $("tagslices").innerHTML = '<div class="muted">无 tag 切片。</div>'; return; }
  let h = `<table><thead><tr><th>模式</th><th>tag</th><th class="num">运行</th>
    <th class="num">success</th><th class="num">验收</th></tr></thead><tbody>`;
  for (const [m,t,n,s,ac] of rows){
    const cls = ac === null || ac === undefined ? "p-na" : (ac >= 0.999 ? "p-ok" : (ac <= 0.001 ? "p-bad" : "p-warn"));
    h += `<tr><td>${esc(m)}</td><td><code>${esc(t)}</code></td><td class="num">${esc(n)}</td>
      <td class="num">${pct(s)}</td><td class="num"><span class="pill ${cls}">${pct(ac)}</span></td></tr>`;
  }
  h += "</tbody></table>";
  $("tagslices").innerHTML = h;
})();
</script>
</body>
</html>
"""


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1])
    if not src.exists():
        print(f"找不到 {src}")
        return 2
    report = json.loads(src.read_text(encoding="utf-8"))
    data = build_dataset(report)
    html = (HTML
            .replace("__SUITE__", escape(str(data["meta"]["suite_id"])))
            .replace("__GENERATED__", escape(str(data["meta"]["generated_at"])))
            .replace("__RUNCOUNT__", str(data["meta"]["run_count"]))
            .replace("__SCHEMA__", escape(str(data["meta"]["schema_version"])))
            .replace("__GATES__", json.dumps(GATES, ensure_ascii=False))
            .replace("__DATA__", json.dumps(data, ensure_ascii=False, default=str)))
    out = src.with_suffix(".html")
    out.write_text(html, encoding="utf-8")
    print(f"已生成 {out}  ({out.stat().st_size/1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
