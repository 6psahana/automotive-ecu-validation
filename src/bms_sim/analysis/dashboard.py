"""Self-contained HTML dashboard for a recorded trace (no external scripts / CDNs: opens offline, attachable to CI).

Layout:  KPI tiles  |  state + contactor timeline  |  small-multiple signal charts on a shared time axis
         (synced crosshair, one tooltip listing every value)  |  cycle-time table  |  state transitions  |  data table
"""
from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from .trace import Trace

# (message, signal, display name) per chart; one y-axis per chart, never two scales on one plot
CHARTS = [
    ("Pack current", "A", [("BMS_Status", "BMS_PackCurrent", "Current")]),
    ("Pack voltage", "V", [("BMS_Status", "BMS_PackVoltage", "Voltage")]),
    ("State of charge", "%", [("BMS_Status", "BMS_SOC", "SOC")]),
    ("Cell voltage extremes", "V", [("BMS_CellStats", "BMS_MaxCellVoltage", "Max cell"),
                                    ("BMS_CellStats", "BMS_MinCellVoltage", "Min cell")]),
    ("Max cell temperature", "°C", [("BMS_Status", "BMS_MaxCellTemp", "Max temp")]),
]
BANDS = [
    ("BMS state", "BMS_Status", "BMS_State",
     {"Standby": "--series-1", "Precharge": "--series-4", "Drive": "--series-3", "Charge": "--series-7",
      "Fault": "--status-critical"}),
    ("Contactors", "BMS_Status", "BMS_ContactorState",
     {"Open": "--neutral", "Precharge": "--series-4", "Closed": "--series-2"}),
]
MAX_POINTS = 3000


def _downsample(t: list[float], v: list[float]) -> tuple[list[float], list[float]]:
    step = max(1, len(t) // MAX_POINTS)
    return [round(x, 4) for x in t[::step]], [round(x, 4) for x in v[::step]]


def build_data(trace: Trace, title: str, tolerance_pct: float = 10.0) -> dict:
    cycles = trace.cycle_stats(tolerance_pct)
    alive = {name: trace.alive_counter_errors(name, sig)
             for name, sig in (("BMS_Status", "BMS_AliveCounter"), ("VCU_Command", "VCU_AliveCounter"))
             if trace.frames_of(name)}
    transitions = trace.transitions("BMS_Status", "BMS_State")
    t_fault = trace.first("BMS_Status", lambda s: str(s["BMS_State"]) == "Fault")
    charts = []
    for name, unit, series in CHARTS:
        out = []
        for i, (msg, sig, label) in enumerate(series):
            t, v = trace.series(msg, sig)
            if t:
                t, v = _downsample(t, v)
                out.append({"name": label, "t": t, "v": v, "color": f"--series-{i + 1}"})
        if out:
            charts.append({"title": name, "unit": unit, "series": out})
    checks_ok = sum(c.verdict == "PASS" for c in cycles)
    return {
        "title": title,
        "meta": {"source": trace.source, "duration": round(trace.duration, 3), "frames": len(trace.frames),
                 "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "tolerance_pct": tolerance_pct},
        "kpis": [
            {"label": "Duration", "value": f"{trace.duration:.2f} s"},
            {"label": "Frames", "value": f"{len(trace.frames):,}"},
            {"label": "Cycle-time checks", "value": f"{checks_ok} / {len(cycles)}",
             "status": "good" if checks_ok == len(cycles) else "critical"},
            {"label": "Alive-counter errors", "value": str(sum(len(e) for e in alive.values())),
             "status": "good" if not any(alive.values()) else "critical"},
            {"label": "State transitions", "value": str(len(transitions))},
            {"label": "First FAULT", "value": f"{t_fault:.3f} s" if t_fault is not None else "none",
             "status": "critical" if t_fault is not None else "good"},
        ],
        "bands": [{"title": bt, "segs": [[round(a, 4), round(b, 4), lab] for a, b, lab in trace.timeline(m, s)],
                   "colors": colors} for bt, m, s, colors in BANDS if trace.frames_of(m)],
        "charts": charts,
        "cycles": [{"name": c.name, "id": f"0x{c.can_id:03X}", "nominal": c.nominal_ms, "count": c.count,
                    "mean": c.mean_ms, "min": c.min_ms, "max": c.max_ms, "std": c.std_ms,
                    "violations": len(c.violations), "verdict": c.verdict} for c in cycles],
        "alive": [{"message": k, "t": round(t, 4), "prev": p, "cur": c} for k, errs in alive.items() for t, p, c in errs],
        "transitions": [{"t": round(t, 4), "from": a, "to": b} for t, a, b in transitions],
        "ids": [{"id": f"0x{r['id']:03X}", "name": r["name"], "count": r["count"]} for r in trace.id_summary()],
    }


def write_dashboard(trace: Trace, path: Path | str, title: str = "BMS trace dashboard",
                    tolerance_pct: float = 10.0) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(build_data(trace, title, tolerance_pct)).replace("</", "<\\/")
    path.write_text(_TEMPLATE.replace("__TITLE__", html.escape(title)).replace("__DATA__", data), encoding="utf-8")
    return path


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
.viz-root{color-scheme:light;
  --surface-1:#ffffff;--page:#f9f9f9;--text-primary:#191919;--text-secondary:#666666;
  --grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.10);--neutral:#c2c2c2;
  --series-1:#257de0;--series-2:#f47230;--series-3:#00b894;--series-4:#f2a600;--series-7:#6a4ce2;
  --status-good:#0aac23;--status-critical:#dc3c3d;--on-fill:#ffffff;--on-light-fill:#0b0b0b;--on-neutral:#0b0b0b}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
  --surface-1:#191919;--page:#0b0b0b;--text-primary:#efefef;--text-secondary:#9c9c9c;
  --grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--neutral:#5a5a5a;--on-neutral:#ffffff;
  --series-1:#338ced;--series-2:#e76624;--series-3:#00a888;--series-4:#d28e05;--series-7:#9887ef}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;
  --surface-1:#191919;--page:#0b0b0b;--text-primary:#efefef;--text-secondary:#9c9c9c;
  --grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--neutral:#5a5a5a;--on-neutral:#ffffff;
  --series-1:#338ced;--series-2:#e76624;--series-3:#00a888;--series-4:#d28e05;--series-7:#9887ef}
*{box-sizing:border-box}
body{margin:0}
.viz-root{font:14px system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--page);color:var(--text-primary);
  min-height:100vh;padding:24px 32px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:28px 0 10px}
.sub{color:var(--text-secondary);font-size:12px;margin-bottom:18px}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.kpi .l{color:var(--text-secondary);font-size:12px}.kpi .v{font-size:22px;font-weight:600;margin-top:4px}
.kpi .s{font-size:12px;margin-top:4px;color:var(--text-secondary)}
.ico{display:inline-block;width:16px;height:16px;border-radius:50%;color:#fff;font-size:11px;line-height:16px;
  text-align:center;margin-right:4px;vertical-align:-2px}
.ico.good{background:var(--status-good)}.ico.critical{background:var(--status-critical)}
.chart-title{font-size:13px;font-weight:600;margin:10px 0 2px}.chart-title span{color:var(--text-secondary);font-weight:400}
.legend{display:flex;gap:14px;font-size:12px;color:var(--text-secondary);margin:2px 0}
.legend i{display:inline-block;width:12px;height:3px;border-radius:2px;margin-right:5px;vertical-align:3px}
.legend b{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
svg{display:block;width:100%;height:auto;overflow:visible}
svg text{fill:var(--text-secondary);font-size:11px;font-variant-numeric:tabular-nums}
.plot:focus{outline:2px solid var(--series-1);outline-offset:2px}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);border:1px solid var(--border);border-radius:8px;
  padding:8px 10px;font-size:12px;box-shadow:0 4px 14px rgba(0,0,0,.15);display:none;min-width:170px;z-index:10}
#tip .h{font-weight:600;margin-bottom:4px}#tip .r{display:flex;justify-content:space-between;gap:16px}
#tip .r span:first-child{color:var(--text-secondary)}#tip i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid)}th{color:var(--text-secondary);font-weight:500}
td.n,th.n{text-align:right}td,th{white-space:nowrap}td:nth-child(1){white-space:normal}
details summary{cursor:pointer;color:var(--text-secondary)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.toggle{float:right;font:inherit;font-size:12px;background:var(--surface-1);color:var(--text-primary);
  border:1px solid var(--border);border-radius:6px;padding:4px 10px;cursor:pointer}
</style></head>
<body><div class="viz-root">
<button class="toggle" id="theme">Toggle dark / light</button>
<h1 id="title"></h1><div class="sub" id="meta"></div>
<div class="kpis" id="kpis"></div>
<h2>Timeline</h2>
<div class="card" id="charts"></div>
<div class="grid2">
 <div><h2>Cycle-time check</h2><div class="card"><table id="cycles"></table></div></div>
 <div><h2>State transitions</h2><div class="card"><table id="trans"></table></div>
      <h2>Frames by ID</h2><div class="card"><table id="ids"></table></div></div>
</div>
<h2>Data table</h2>
<div class="card"><details><summary>Signal values, resampled every 100 ms (table view of the charts)</summary>
<table id="datatable"></table></details></div>
<div id="tip" role="status" aria-live="polite"></div>
</div>
<script type="application/json" id="data">__DATA__</script>
<script>
"use strict";
const D = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs = {}, parent) => { const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (parent) parent.appendChild(e); return e; };
const h = (tag, text, parent, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls; if (parent) parent.appendChild(e); return e; };
const fmt = (v, d = 2) => v === null || v === undefined ? "–" : Number(v).toFixed(d);

$("theme").onclick = () => { const r = document.documentElement;
  const dark = r.dataset.theme ? r.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  r.dataset.theme = dark ? "light" : "dark"; };
$("title").textContent = D.title;
$("meta").textContent = `${D.meta.source} · ${D.meta.frames} frames · ${D.meta.duration} s · cycle tolerance ±${D.meta.tolerance_pct} % · generated ${D.meta.generated}`;

// ---------------------------------------------------------------- KPI tiles (status = icon + label, never colour alone)
for (const k of D.kpis) {
  const c = h("div", undefined, $("kpis"), "card kpi");
  h("div", k.label, c, "l"); h("div", k.value, c, "v");
  if (k.status) { const s = h("div", undefined, c, "s"); const i = h("span", k.status === "good" ? "✓" : "!", s, "ico " + k.status);
    i.setAttribute("aria-hidden", "true"); s.appendChild(document.createTextNode(k.status === "good" ? "OK" : "Attention")); }
}

// ---------------------------------------------------------------- shared time axis
const W = 960, ML = 56, MR = 70, PW = W - ML - MR;
const T1 = Math.max(D.meta.duration, 0.001);
const X = t => ML + (t / T1) * PW;
const tFromX = x => Math.min(T1, Math.max(0, (x - ML) / PW * T1));
function niceTicks(lo, hi, n) {
  const span = hi - lo || 1, raw = span / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  const out = []; for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(10)); return out;
}
const xTicks = niceTicks(0, T1, 8);
const plots = [];   // {svg, cross, H}

function addCrosshair(svg, top, bottom) {
  const line = el("line", {x1: 0, x2: 0, y1: top, y2: bottom, stroke: "var(--text-secondary)", "stroke-width": 1, visibility: "hidden"}, svg);
  return line;
}

// ---------------------------------------------------------------- state bands (labels inside segments + legend)
const charts = $("charts");
for (const b of D.bands) {
  h("div", b.title, charts, "chart-title");
  const lg = h("div", undefined, charts, "legend");
  for (const [lab, v] of Object.entries(b.colors)) { const s = h("span", undefined, lg); const sw = h("b", undefined, s);
    sw.style.background = `var(${v})`; s.appendChild(document.createTextNode(lab === "Fault" ? "⚠ Fault" : lab)); }
  const H = 30, svg = el("svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": b.title + " timeline"}, charts);
  for (const [a, e, lab] of b.segs) {
    const x0 = X(a), w = Math.max(1, X(e) - x0 - 2);   // 2 px surface gap between segments
    const color = b.colors[lab] || "--neutral";
    el("rect", {x: x0, y: 2, width: w, height: H - 4, rx: 4, fill: `var(${color})`}, svg);
    if (w > 64) { const t = el("text", {x: x0 + 8, y: H / 2 + 4}, svg); t.textContent = lab === "Fault" ? "⚠ Fault" : lab;
      t.style.fill = color === "--series-4" ? "var(--on-light-fill)" : color === "--neutral" ? "var(--on-neutral)" : "var(--on-fill)";
      t.style.fontWeight = 600; }
  }
  plots.push({svg, cross: addCrosshair(svg, 0, H), kind: "band", band: b});
}

// ---------------------------------------------------------------- signal charts (small multiples, one y-axis each)
for (const c of D.charts) {
  const ttl = h("div", undefined, charts, "chart-title"); ttl.textContent = c.title + " "; h("span", `(${c.unit})`, ttl);
  if (c.series.length > 1) { const lg = h("div", undefined, charts, "legend");
    for (const s of c.series) { const sp = h("span", undefined, lg); const i = h("i", undefined, sp); i.style.background = `var(${s.color})`;
      sp.appendChild(document.createTextNode(s.name)); } }
  const H = 150, MT = 8, MB = 22, PH = H - MT - MB;
  let lo = Infinity, hi = -Infinity;
  for (const s of c.series) for (const v of s.v) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  if (lo === hi) { lo -= 1; hi += 1; } const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const yt = niceTicks(lo, hi, 4); lo = Math.min(lo, yt[0]); hi = Math.max(hi, yt[yt.length - 1]);
  const Y = v => MT + PH - (v - lo) / (hi - lo) * PH;
  const svg = el("svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${c.title} over time`}, charts);
  for (const v of yt) { el("line", {x1: ML, x2: W - MR, y1: Y(v), y2: Y(v), stroke: "var(--grid)", "stroke-width": 1}, svg);
    const t = el("text", {x: ML - 8, y: Y(v) + 4, "text-anchor": "end"}, svg); t.textContent = +v.toFixed(3); }
  el("line", {x1: ML, x2: W - MR, y1: MT + PH, y2: MT + PH, stroke: "var(--axis)", "stroke-width": 1}, svg);
  for (const v of xTicks) { const t = el("text", {x: X(v), y: H - 6, "text-anchor": "middle"}, svg); t.textContent = v + " s"; }
  const ends = [];
  for (const s of c.series) {
    let d = ""; s.t.forEach((t, i) => { d += (i ? "L" : "M") + X(t).toFixed(1) + " " + Y(s.v[i]).toFixed(1); });
    el("path", {d, fill: "none", stroke: `var(${s.color})`, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round"}, svg);
    ends.push({name: s.name, x: X(s.t[s.t.length - 1]) + 6, y: Y(s.v[s.v.length - 1]) + 4});
  }
  if (c.series.length > 1) {      // direct labels at the line ends, pushed apart when the lines converge
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 13);
    for (const e of ends) { const lt = el("text", {x: e.x, y: e.y}, svg); lt.textContent = e.name; }
  }
  const p = {svg, cross: addCrosshair(svg, MT, MT + PH), kind: "chart", chart: c, Y};
  p.dots = c.series.map(s => el("circle", {r: 4, fill: `var(${s.color})`, stroke: "var(--surface-1)", "stroke-width": 2, visibility: "hidden"}, svg));
  plots.push(p);
}

// ---------------------------------------------------------------- crosshair + one tooltip for every series
function nearest(ts, t) { let lo = 0, hi = ts.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (ts[m] < t) lo = m; else hi = m; }
  return Math.abs(ts[lo] - t) <= Math.abs(ts[hi] - t) ? lo : hi; }
function segAt(segs, t) { return segs.find(s => t >= s[0] && t <= s[1]) || segs[segs.length - 1]; }
const tip = $("tip");
let cursorT = 0;
function show(t, clientX, clientY) {
  cursorT = t; tip.replaceChildren(); h("div", `t = ${t.toFixed(3)} s`, tip, "h");
  for (const p of plots) {
    const x = X(t); p.cross.setAttribute("x1", x); p.cross.setAttribute("x2", x); p.cross.setAttribute("visibility", "visible");
    if (p.kind === "band") { const s = segAt(p.band.segs, t); if (!s) continue;
      const r = h("div", undefined, tip, "r"); h("span", p.band.title, r); h("span", s[2] === "Fault" ? "⚠ Fault" : s[2], r); }
    else p.chart.series.forEach((s, k) => { const i = nearest(s.t, t);
      p.dots[k].setAttribute("cx", X(s.t[i])); p.dots[k].setAttribute("cy", p.Y(s.v[i])); p.dots[k].setAttribute("visibility", "visible");
      const r = h("div", undefined, tip, "r"); const n = h("span", undefined, r); const dot = h("i", undefined, n);
      dot.style.background = `var(${s.color})`; n.appendChild(document.createTextNode(s.name));
      h("span", `${fmt(s.v[i], 3)} ${p.chart.unit}`, r); });
  }
  tip.style.display = "block";
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  tip.style.left = Math.min(window.innerWidth - tw - 8, clientX + 16) + "px";
  tip.style.top = Math.max(8, Math.min(window.innerHeight - th - 8, clientY - th / 2)) + "px";
}
function hide() { tip.style.display = "none";
  for (const p of plots) { p.cross.setAttribute("visibility", "hidden"); (p.dots || []).forEach(d => d.setAttribute("visibility", "hidden")); } }
for (const p of plots) {
  p.svg.classList.add("plot"); p.svg.setAttribute("tabindex", "0");
  p.svg.addEventListener("pointermove", ev => { const r = p.svg.getBoundingClientRect();
    show(tFromX((ev.clientX - r.left) / r.width * W), ev.clientX, ev.clientY); });
  p.svg.addEventListener("pointerleave", hide); p.svg.addEventListener("blur", hide);
  p.svg.addEventListener("keydown", ev => { if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return; ev.preventDefault();
    const t = Math.min(T1, Math.max(0, cursorT + (ev.key === "ArrowRight" ? 1 : -1) * T1 / 100));
    const r = p.svg.getBoundingClientRect(); show(t, r.left + X(t) / W * r.width, r.top + r.height / 2); });
}

// ---------------------------------------------------------------- tables
function table(node, cols, rows) {
  const tr = h("tr", undefined, node); for (const [label, , num] of cols) h("th", label, tr, num ? "n" : "");
  for (const row of rows) { const r = h("tr", undefined, node); for (const [, get, num] of cols) {
    const v = get(row); const td = h("td", undefined, r, num ? "n" : ""); if (v instanceof Node) td.appendChild(v); else td.textContent = v; } }
}
function verdict(v) { const s = document.createElement("span"); const ok = v === "PASS";
  const i = h("span", ok ? "✓" : "!", s, "ico " + (ok ? "good" : "critical")); i.setAttribute("aria-hidden", "true");
  s.appendChild(document.createTextNode(v)); return s; }
table($("cycles"), [["Message", r => `${r.name} (${r.id})`], ["Nominal ms", r => r.nominal, 1], ["Frames", r => r.count, 1],
  ["Mean", r => fmt(r.mean), 1], ["Min", r => fmt(r.min), 1], ["Max", r => fmt(r.max), 1], ["Std", r => fmt(r.std), 1],
  ["Violations", r => r.violations, 1], ["Verdict", r => verdict(r.verdict)]], D.cycles);
table($("trans"), [["t (s)", r => r.t.toFixed(3), 1], ["From", r => r.from], ["To", r => r.to]],
  D.transitions.length ? D.transitions : []);
if (!D.transitions.length) h("p", "No state transitions in this trace.", $("trans").parentNode);
table($("ids"), [["ID", r => r.id], ["Name", r => r.name], ["Frames", r => r.count, 1]], D.ids);

// data table: every series resampled on a 100 ms grid (max 600 rows)
const step = Math.max(0.1, T1 / 600), grid = []; for (let t = 0; t <= T1 + 1e-9; t += step) grid.push(t);
const cols = [["t (s)", t => t.toFixed(2), 1]];
for (const b of D.bands) cols.push([b.title, t => { const s = segAt(b.segs, t); return s ? s[2] : "–"; }]);
for (const c of D.charts) for (const s of c.series) cols.push([`${s.name} (${c.unit})`, t => fmt(s.v[nearest(s.t, t)], 3), 1]);
table($("datatable"), cols, grid);
</script></body></html>
"""
