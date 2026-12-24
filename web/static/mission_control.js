"use strict";

const mcState = {
  viewMode: "live", // "live" | "report"
  replaying: false,
  selectedToolFilter: null,
  eventSource: null,
  timerHandle: null,
  replayTimers: [],
  runStartMs: 0,
  status: "IDLE",
  fsmState: "IDLE",
  visitedStates: new Set(),
  query: "",
  provider: "ollama",
  model: "",
  mode: "native",
  llmTurns: 0,
  llmMetrics: [],
  toolRecords: [],
  toolCounts: {},
  toolStatus: {},
  transitions: [],
  failures: [],
  guardrailsBlocked: 0,
  sourcesCount: 0,
  activeTasks: 0,
  logLines: [],
  reportsCache: [],
  selectedReport: null,
  usedWires: new Set(),
  wireElements: {},
  wireDeactivateTimers: {},
  // Sürekli fabrika animasyonu durumu
  factoryInterval: null,
  activeToolKey: null,
  factoryPhaseLabel: "",
  phaseStartMs: 0,
};

const el = {
  sseBadge: document.getElementById("sse-badge"),
  sseText: document.getElementById("sse-text"),
  title: document.getElementById("mc-title"),
  subtitle: document.getElementById("mc-subtitle"),
  statusPill: document.getElementById("mc-status-pill"),
  clock: document.getElementById("mc-clock"),
  runSelector: document.getElementById("run-selector"),
  replayBtn: document.getElementById("replay-btn"),
  replaySpeed: document.getElementById("replay-speed"),
  pipeline: document.getElementById("mc-pipeline"),
  archBoard: document.getElementById("arch-board"),
  archWires: document.getElementById("arch-wires"),
  archWiresPaths: document.getElementById("arch-wires-paths"),
  archWiresPulses: document.getElementById("arch-wires-pulses"),
  archEdgePill: document.getElementById("arch-edge-pill"),
  archHostInfo: document.getElementById("arch-host-info"),
  factoryBar: document.getElementById("factory-bar"),
  factoryGear: document.getElementById("factory-gear"),
  factoryStatusText: document.getElementById("factory-status-text"),
  factoryRpm: document.getElementById("factory-rpm"),
  loopGear: document.getElementById("loop-gear"),
  nodeSource: document.getElementById("node-source"),
  sourceDot: document.getElementById("source-dot"),
  nodeAgentLoop: document.getElementById("node-agent-loop"),
  loopTurnCount: document.getElementById("loop-turn-count"),
  loopModelLabel: document.getElementById("loop-model-label"),
  loopModePill: document.getElementById("loop-mode-pill"),
  nodeGuardrails: document.getElementById("node-guardrails"),
  grBlockedCount: document.getElementById("gr-blocked-count"),
  archLiveLine: document.getElementById("arch-live-line"),
  runMetaBadge: document.getElementById("run-meta-badge"),
  kpiTurns: document.getElementById("kpi-turns"),
  kpiTools: document.getElementById("kpi-tools"),
  kpiActive: document.getElementById("kpi-active"),
  kpiFailed: document.getElementById("kpi-failed"),
  kpiFailedSub: document.getElementById("kpi-failed-sub"),
  kpiRecovered: document.getElementById("kpi-recovered"),
  kpiGuardrails: document.getElementById("kpi-guardrails"),
  kpiLatency: document.getElementById("kpi-latency"),
  kpiCost: document.getElementById("kpi-cost"),
  kpiSources: document.getElementById("kpi-sources"),
  failuresCountBadge: document.getElementById("failures-count-badge"),
  failuresList: document.getElementById("failures-list"),
  consoleEl: document.getElementById("mc-console"),
  ioList: document.getElementById("mc-io-list"),
  fsmBody: document.getElementById("mc-fsm-body"),
  copyLogsBtn: document.getElementById("copy-logs-btn"),
  toast: document.getElementById("mc-toast"),
};

const TOOL_LABELS = {
  web_search: "Web Search",
  search_wikipedia: "Wikipedia",
  fetch_webpage: "Page Reader",
  memory: "Past Memory",
  save_report: "Report Writer",
  delivery: "Delivery",
};

function escapeHtml(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg) {
  el.toast.textContent = msg;
  el.toast.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.toast.classList.add("hidden"), 2400);
}

function formatMs(ms) {
  const n = Math.max(0, Number(ms) || 0);
  if (n < 1000) return `${Math.round(n)} ms`;
  return `${(n / 1000).toFixed(2)} s`;
}

function formatClock(ms) {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function toolGroupKey(toolName) {
  if (toolName === "list_past_reports" || toolName === "read_past_report") return "memory";
  return toolName;
}

function providerCostLabel(provider) {
  if (provider === "gemini") return "Gemini · Free tier";
  if (provider === "groq") return "Groq · Free tier";
  return "Ollama · $0.00";
}

// ============================================================
// Dynamic SVG Bézier Wire Engine & Animated Pulses
// ============================================================
function _svgEl(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, String(v)));
  return node;
}

function drawArchitectureWires() {
  if (!el.archBoard || !el.archWiresPaths) return;
  const boardRect = el.archBoard.getBoundingClientRect();
  if (boardRect.width === 0 || boardRect.height === 0) return;

  el.archWires.setAttribute("viewBox", `0 0 ${boardRect.width} ${boardRect.height}`);
  el.archWiresPaths.innerHTML = "";
  mcState.wireElements = {};

  const rel = (node) => {
    const r = node.getBoundingClientRect();
    return {
      left: r.left - boardRect.left,
      right: r.right - boardRect.left,
      top: r.top - boardRect.top,
      bottom: r.bottom - boardRect.top,
      cx: r.left - boardRect.left + r.width / 2,
      cy: r.top - boardRect.top + r.height / 2,
    };
  };

  const addWire = (key, d) => {
    const path = _svgEl("path", {
      d,
      class: mcState.usedWires.has(key) ? "wire-path used" : "wire-path",
      "data-wire": key,
    });
    el.archWiresPaths.appendChild(path);
    mcState.wireElements[key] = path;
  };

  const src = rel(el.nodeSource);
  const loop = rel(el.nodeAgentLoop);
  const gr = rel(el.nodeGuardrails);

  // Web Arayüzü -> AGENT LOOP
  const sx1 = src.right;
  const sy1 = src.cy;
  const sx2 = loop.left;
  const sy2 = loop.cy;
  const smx = (sx1 + sx2) / 2;
  addWire("source->loop", `M ${sx1} ${sy1} C ${smx} ${sy1}, ${smx} ${sy2}, ${sx2} ${sy2}`);

  // AGENT LOOP <-> GUARDRAILS
  addWire("loop->guardrails", `M ${loop.cx} ${loop.bottom} L ${gr.cx} ${gr.top}`);

  // AGENT LOOP -> Her bir araç kartı (yumuşak S-eğrisi)
  document.querySelectorAll(".tool-card[data-toolcard]").forEach((card) => {
    const key = card.dataset.toolcard;
    const tr = rel(card);
    const x1 = loop.right;
    const y1 = loop.cy;
    const x2 = tr.left;
    const y2 = tr.cy;
    const dx = Math.max(24, (x2 - x1) * 0.52);
    addWire(`loop->${key}`, `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`);
  });
}

function pingNode(nodeEl) {
  if (!nodeEl) return;
  nodeEl.classList.remove("node-ping");
  // Reflow tetikle
  void nodeEl.offsetWidth;
  nodeEl.classList.add("node-ping");
}

function fireWirePulse(wireKey, opts = {}) {
  const {
    direction = "forward",
    color = "#38bdf8",
    durationMs = 520,
    targetEl = null,
    label = "",
    isError = false,
    keepActive = false,
  } = opts;

  if (label) {
    el.archEdgePill.textContent = label;
  }

  mcState.usedWires.add(wireKey);
  const path = mcState.wireElements[wireKey];
  if (!path) return;

  path.classList.add("used");
  path.classList.remove("active-forward", "active-reverse", "active-error");
  if (isError) path.classList.add("active-error");
  else if (direction === "reverse") path.classList.add("active-reverse");
  else path.classList.add("active-forward");

  clearTimeout(mcState.wireDeactivateTimers[wireKey]);
  if (!keepActive) {
    mcState.wireDeactivateTimers[wireKey] = setTimeout(() => {
      path.classList.remove("active-forward", "active-reverse", "active-error");
    }, durationMs + 340);
  }

  let totalLen = 0;
  try {
    totalLen = path.getTotalLength();
  } catch {
    return;
  }
  if (!totalLen || totalLen < 4) return;

  // 3 parcali kuyruklu parlak kuyrukluyildiz (comet) parcacigi
  const group = _svgEl("g");
  const halo = _svgEl("circle", { r: 14, fill: color, opacity: 0.24 });
  const tail2 = _svgEl("circle", { r: 3.4, fill: color, opacity: 0.45 });
  const tail1 = _svgEl("circle", { r: 4.8, fill: color, opacity: 0.72 });
  const body = _svgEl("circle", { r: 6.4, fill: color, filter: "url(#mc-glow)" });
  const core = _svgEl("circle", { r: 3.1, fill: "#ffffff", opacity: 0.95 });
  group.appendChild(halo);
  group.appendChild(tail2);
  group.appendChild(tail1);
  group.appendChild(body);
  group.appendChild(core);
  el.archWiresPulses.appendChild(group);

  const startTime = performance.now();
  const place = (node, fraction) => {
    const clamped = Math.max(0, Math.min(1, fraction));
    const d = direction === "reverse" ? totalLen * (1 - clamped) : totalLen * clamped;
    const pt = path.getPointAtLength(d);
    node.setAttribute("cx", String(pt.x));
    node.setAttribute("cy", String(pt.y));
  };

  const animateDot = (now) => {
    const rawT = Math.min(1, (now - startTime) / durationMs);
    const eased = rawT < 0.5 ? 2 * rawT * rawT : 1 - Math.pow(-2 * rawT + 2, 2) / 2;
    try {
      place(halo, eased);
      place(body, eased);
      place(core, eased);
      place(tail1, eased - 0.08);
      place(tail2, eased - 0.16);
    } catch {
      group.remove();
      return;
    }

    if (rawT < 1) {
      requestAnimationFrame(animateDot);
    } else {
      group.remove();
      if (targetEl) pingNode(targetEl);
    }
  };
  requestAnimationFrame(animateDot);
}

function fireWireBurst(wireKey, opts = {}, count = 3, gapMs = 95) {
  for (let i = 0; i < count; i++) {
    setTimeout(() => fireWirePulse(wireKey, { ...opts, label: i === 0 ? opts.label : "" }), i * gapMs);
  }
}

function setFactoryVisual(mode, text = "", rpmText = "0 Hz") {
  el.factoryBar.classList.remove("is-running", "is-done", "is-error");
  el.factoryGear.classList.remove("spinning");
  el.loopGear.classList.remove("spinning");
  el.nodeAgentLoop.classList.remove("is-running");

  if (mode === "running") {
    el.factoryBar.classList.add("is-running");
    el.factoryGear.classList.add("spinning");
    el.loopGear.classList.add("spinning");
    el.nodeAgentLoop.classList.add("is-running");
  } else if (mode === "done") {
    el.factoryBar.classList.add("is-done");
  } else if (mode === "error") {
    el.factoryBar.classList.add("is-error");
  }
  if (text) el.factoryStatusText.textContent = text;
  el.factoryRpm.textContent = rpmText;
}

function startFactoryLoop() {
  stopFactoryLoop(false);
  mcState.phaseStartMs = performance.now();
  setFactoryVisual("running", "MAKİNE ÇALIŞIYOR — Canlı veri akışı aktif", "2.4 Hz");

  mcState.factoryInterval = setInterval(() => {
    if (mcState.status !== "RUNNING" && mcState.status !== "PLANNING" && mcState.status !== "SEARCHING" && mcState.status !== "READING" && mcState.status !== "SYNTHESIZING" && mcState.status !== "SAVING") {
      stopFactoryLoop(false);
      return;
    }

    const phaseSec = ((performance.now() - mcState.phaseStartMs) / 1000).toFixed(1);
    const activeTool = mcState.activeToolKey;

    if (activeTool) {
      const card = document.querySelector(`.tool-card[data-toolcard="${activeTool}"]`);
      const toolLabel = TOOL_LABELS[activeTool] || activeTool;
      setFactoryVisual("running", `MAKİNE ÇALIŞIYOR — ${toolLabel} yürütülüyor (${phaseSec}s)`, "3.2 Hz");
      fireWirePulse(`loop->${activeTool}`, {
        direction: "forward",
        color: "#22d3ee",
        durationMs: 490,
        targetEl: card,
        keepActive: true,
        label: `AGENT LOOP ━━●━━▶ ${toolLabel}`,
      });
      return;
    }

    if (mcState.fsmState === "SYNTHESIZING") {
      setFactoryVisual("running", `MAKİNE ÇALIŞIYOR — Nihai rapor sentezleniyor (${phaseSec}s)`, "2.8 Hz");
      fireWirePulse("loop->save_report", {
        direction: "forward",
        color: "#c084fc",
        durationMs: 520,
        keepActive: true,
        label: "AGENT LOOP ━━●━━▶ SENTEZ",
      });
      return;
    }

    if (mcState.fsmState === "SAVING") {
      const card = document.querySelector('.tool-card[data-toolcard="save_report"]');
      setFactoryVisual("running", `MAKİNE ÇALIŞIYOR — Rapor kaydediliyor (${phaseSec}s)`, "2.6 Hz");
      fireWirePulse("loop->save_report", {
        direction: "forward",
        color: "#10b981",
        durationMs: 480,
        targetEl: card,
        keepActive: true,
        label: "AGENT LOOP ━━●━━▶ Report Writer",
      });
      return;
    }

    // PLANNING veya başlangıç bekleme (model düşünürken sürekli aktif görünür!)
    const thoughtText = mcState.factoryPhaseLabel || "Model düşünüyor ve sıradaki adımı planlıyor";
    setFactoryVisual("running", `MAKİNE ÇALIŞIYOR — ${thoughtText} (${phaseSec}s)`, "2.4 Hz");
    fireWirePulse("source->loop", {
      direction: "forward",
      color: "#38bdf8",
      durationMs: 500,
      targetEl: el.nodeAgentLoop,
      keepActive: true,
      label: `AGENT LOOP ⚙ (${phaseSec}s)`,
    });
    // Periyodik guardrail kontrol sinyali
    if (Math.random() < 0.45) {
      fireWirePulse("loop->guardrails", {
        direction: "forward",
        color: "#a855f7",
        durationMs: 420,
        keepActive: false,
      });
    }
  }, 430);
}

function stopFactoryLoop(clearWires = true, finalMode = "idle", finalText = "") {
  if (mcState.factoryInterval) {
    clearInterval(mcState.factoryInterval);
    mcState.factoryInterval = null;
  }
  mcState.activeToolKey = null;
  if (clearWires) {
    Object.values(mcState.wireElements).forEach((p) => {
      p.classList.remove("active-forward", "active-reverse", "active-error");
    });
  }
  if (finalMode === "done") {
    setFactoryVisual("done", finalText || "TAMAMLANDI — Makine temiz şekilde durdu", "0 Hz");
  } else if (finalMode === "error") {
    setFactoryVisual("error", finalText || "DURDURULDU — Hata veya iptal nedeniyle durdu", "0 Hz");
  } else {
    setFactoryVisual("idle", finalText || "BEKLEMEDE — Yeni araştırma başladığında makine otomatik çalışır", "0 Hz");
  }
}

// ============================================================
// Timers & State Reset
// ============================================================
function setReplayButtonState(isPlaying) {
  mcState.replaying = isPlaying;
  el.replayBtn.textContent = isPlaying ? "■ Durdur" : "▶ Replay";
}

function stopReplayTimers() {
  mcState.replayTimers.forEach((id) => clearTimeout(id));
  mcState.replayTimers = [];
  setReplayButtonState(false);
}

function startClock() {
  stopClock();
  mcState.runStartMs = performance.now();
  el.clock.textContent = "00:00";
  mcState.timerHandle = setInterval(() => {
    el.clock.textContent = formatClock(performance.now() - mcState.runStartMs);
  }, 250);
}

function stopClock(finalMs = null) {
  if (mcState.timerHandle) {
    clearInterval(mcState.timerHandle);
    mcState.timerHandle = null;
  }
  if (finalMs !== null && Number.isFinite(finalMs)) {
    el.clock.textContent = formatClock(finalMs);
  }
}

function resetVisualState() {
  stopFactoryLoop(true, "idle");
  mcState.status = "IDLE";
  mcState.fsmState = "IDLE";
  mcState.visitedStates = new Set();
  mcState.llmTurns = 0;
  mcState.llmMetrics = [];
  mcState.toolRecords = [];
  mcState.toolCounts = {};
  mcState.toolStatus = {};
  mcState.transitions = [];
  mcState.failures = [];
  mcState.guardrailsBlocked = 0;
  mcState.sourcesCount = 0;
  mcState.activeTasks = 0;
  mcState.logLines = [];
  mcState.usedWires = new Set();
  mcState.activeToolKey = null;
  mcState.factoryPhaseLabel = "";
  el.consoleEl.innerHTML = "";
  el.archWiresPulses.innerHTML = "";
  el.archEdgePill.textContent = "Beklemede";
  Object.values(mcState.wireElements).forEach((p) => {
    p.className.baseVal = "wire-path";
  });
  renderAll();
}

function appendLog(tag, tagClass, message, ts = null, elapsedMs = null) {
  const t = ts || new Date().toTimeString().slice(0, 8);
  const msText = elapsedMs !== null && elapsedMs !== undefined ? `(+${formatMs(elapsedMs)})` : "";
  mcState.logLines.push(`[${t}] ${tag} ${message} ${msText}`.trim());

  const div = document.createElement("div");
  div.className = "log-line";
  div.innerHTML =
    `<span class="log-ts">[${escapeHtml(t)}]</span>` +
    `<span class="log-tag ${escapeHtml(tagClass)}">${escapeHtml(tag)}</span>` +
    `${escapeHtml(message)}` +
    (msText ? `<span class="log-ms">${escapeHtml(msText)}</span>` : "");
  el.consoleEl.appendChild(div);
  el.consoleEl.scrollTop = el.consoleEl.scrollHeight;
}

function renderAll() {
  el.title.textContent = mcState.query || "Araştırma Bekleniyor";
  el.subtitle.textContent = mcState.query
    ? `Sağlayıcı: ${mcState.provider} • Model: ${mcState.model || "-"} • Mod: ${mcState.mode}`
    : "Ajan Arayüzü sekmesinden bir araştırma başlattığında bu ekran otomatik olarak canlı takip eder.";

  const pill = el.statusPill;
  pill.className = "mc-status-pill";
  if (
    mcState.status === "RUNNING" ||
    (mcState.status !== "IDLE" && mcState.status !== "COMPLETED" && mcState.status !== "ERROR" && mcState.status !== "CANCELLED")
  ) {
    pill.textContent = "RUNNING";
    pill.classList.add("running");
    el.sourceDot.classList.add("active");
    el.nodeAgentLoop.classList.add("active");
  } else if (mcState.status === "COMPLETED") {
    pill.textContent = "DONE";
    pill.classList.add("done");
    el.sourceDot.classList.remove("active");
    el.nodeAgentLoop.classList.remove("active");
  } else if (mcState.status === "ERROR" || mcState.status === "CANCELLED") {
    pill.textContent = mcState.status;
    pill.classList.add("error");
    el.sourceDot.classList.remove("active");
    el.nodeAgentLoop.classList.remove("active");
  } else {
    pill.textContent = "IDLE";
    el.sourceDot.classList.remove("active");
    el.nodeAgentLoop.classList.remove("active");
  }

  el.runMetaBadge.textContent = mcState.fsmState;

  // Pipeline Stages
  el.pipeline.querySelectorAll(".stage").forEach((stageEl) => {
    const s = stageEl.dataset.stage;
    stageEl.classList.remove("active", "visited", "delivered");
    if (s === "REQUEST" && (mcState.status !== "IDLE" || mcState.visitedStates.size > 0)) {
      stageEl.classList.add("visited");
    } else if (s === "COMPLETED" && mcState.fsmState === "COMPLETED") {
      stageEl.classList.add("delivered");
    } else if (s === mcState.fsmState) {
      stageEl.classList.add("active");
    } else if (mcState.visitedStates.has(s)) {
      stageEl.classList.add("visited");
    }
  });

  // Core Cards
  el.loopTurnCount.textContent = String(mcState.llmTurns);
  el.loopModelLabel.textContent = `${mcState.provider} • ${mcState.model || "-"}`;
  el.loopModePill.textContent = mcState.mode;
  el.grBlockedCount.textContent = String(mcState.guardrailsBlocked);
  el.nodeGuardrails.classList.toggle("triggered", mcState.guardrailsBlocked > 0);

  // Tool Cards
  document.querySelectorAll(".tool-card").forEach((card) => {
    const key = card.dataset.toolcard;
    const countEl = card.querySelector(".tc-count");
    const statusEl = card.querySelector(".tc-status");
    card.classList.remove("running", "ok", "error", "selected");
    if (mcState.selectedToolFilter === key) card.classList.add("selected");
    statusEl.className = "tc-status";

    if (key === "delivery") {
      countEl.textContent = String(mcState.sourcesCount);
      if (mcState.fsmState === "COMPLETED") {
        card.classList.add("ok");
        statusEl.textContent = "delivered";
        statusEl.classList.add("ok");
      } else {
        statusEl.textContent = mcState.sourcesCount > 0 ? "ready" : "idle";
      }
      return;
    }

    const count = mcState.toolCounts[key] || 0;
    const st = mcState.toolStatus[key] || "idle";
    countEl.textContent = String(count);
    statusEl.textContent = st;
    if (st === "running") { card.classList.add("running"); statusEl.classList.add("running"); }
    else if (st === "ok") { card.classList.add("ok"); statusEl.classList.add("ok"); }
    else if (st === "error") { card.classList.add("error"); statusEl.classList.add("error"); }
    else if (st === "recovered") { card.classList.add("ok"); statusEl.classList.add("recovered"); }
  });

  // 8 KPI Cards
  el.kpiTurns.textContent = String(mcState.llmTurns);
  el.kpiTools.textContent = String(mcState.toolRecords.length);
  el.kpiActive.textContent = String(mcState.activeTasks);

  const failedCount = mcState.failures.length;
  const recoveredCount = mcState.failures.filter((f) => f.status === "RECOVERED").length;
  el.kpiFailed.textContent = String(failedCount);
  el.kpiFailedSub.textContent =
    failedCount > 0 && recoveredCount === failedCount ? "Failed · all recovered" : "Failed calls";
  el.kpiRecovered.textContent = String(recoveredCount);
  el.kpiGuardrails.textContent = String(mcState.guardrailsBlocked);

  const avgMs = mcState.llmMetrics.length
    ? Math.round(
        mcState.llmMetrics.reduce((acc, m) => acc + (Number(m.duration_ms) || 0), 0) / mcState.llmMetrics.length
      )
    : 0;
  el.kpiLatency.textContent = formatMs(avgMs);
  el.kpiCost.textContent = providerCostLabel(mcState.provider);
  el.kpiSources.textContent = `${mcState.sourcesCount} sources verified`;

  // Failures panel
  el.failuresCountBadge.textContent = `${failedCount} olay`;
  if (!failedCount) {
    el.failuresList.innerHTML =
      '<div class="no-failure-box">Henüz hata veya guardrail engellemesi yok. Bir araç hata verdiğinde veya güvenlik duvarı devreye girdiğinde ajanın kendini nasıl kurtardığı burada görünür.</div>';
  } else {
    el.failuresList.innerHTML = mcState.failures
      .map((f) => {
        const isRec = f.status === "RECOVERED";
        return `
          <div class="failure-card ${isRec ? "recovered" : ""}">
            <div class="fc-top">
              <span class="fc-tool">✕ ${escapeHtml(f.tool)} (adım ${escapeHtml(f.step)})</span>
              <span class="fc-badges">
                <span class="fc-badge ${f.guardrail_blocked ? "fc-badge-guard" : "fc-badge-tool"}">${f.guardrail_blocked ? "GUARDRAIL" : "TOOL"}</span>
                <span class="fc-badge ${isRec ? "fc-badge-rec" : "fc-badge-open"}">${escapeHtml(f.status)}</span>
              </span>
            </div>
            <div class="fc-error">${escapeHtml(f.error)}</div>
            ${f.reaction ? `<div class="fc-reaction">↳ ${escapeHtml(f.reaction)}</div>` : ""}
          </div>
        `;
      })
      .join("");
  }

  // Tool I/O JSON inspector (opsiyonel secili arac filtresi)
  const visibleTools = mcState.selectedToolFilter
    ? mcState.toolRecords.filter((rec) => toolGroupKey(rec.tool) === mcState.selectedToolFilter)
    : mcState.toolRecords;

  if (!visibleTools.length) {
    el.ioList.innerHTML = mcState.selectedToolFilter
      ? `<p class="empty-hint"><code>${escapeHtml(mcState.selectedToolFilter)}</code> aracı için kayıt yok. Filtreyi kaldırmak için karta tekrar tıkla.</p>`
      : '<p class="empty-hint">Henüz çalıştırılmış araç yok.</p>';
  } else {
    el.ioList.innerHTML = visibleTools
      .map((rec, i) => {
        const statusLabel = rec.ok === true ? "✅ OK" : rec.ok === false ? "⚠️ HATA" : "⏳ Çalışıyor";
        const dur = rec.duration_ms !== undefined ? formatMs(rec.duration_ms) : "...";
        return `
          <details class="io-card" ${i === visibleTools.length - 1 ? "open" : ""}>
            <summary>
              <span><strong>[Adım ${escapeHtml(rec.step)}]</strong> <code>${escapeHtml(rec.tool)}</code> — ${escapeHtml(rec.summary || "")}</span>
              <span>${statusLabel} • ${escapeHtml(dur)}</span>
            </summary>
            <div class="io-card-body">
              <div>
                <div class="io-box-label">Girdi (args JSON)</div>
                <pre class="io-pre">${escapeHtml(JSON.stringify(rec.args || {}, null, 2))}</pre>
              </div>
              <div>
                <div class="io-box-label">Ham Çıktı (raw_output JSON)</div>
                <pre class="io-pre">${escapeHtml(JSON.stringify(rec.raw_output ?? { summary: rec.summary || "" }, null, 2))}</pre>
              </div>
            </div>
          </details>
        `;
      })
      .join("");
  }

  // FSM Transitions Table
  if (!mcState.transitions.length) {
    el.fsmBody.innerHTML =
      '<tr><td colspan="6" class="empty-hint" style="text-align:center;">Henüz durum geçişi yok.</td></tr>';
  } else {
    el.fsmBody.innerHTML = mcState.transitions
      .map(
        (t, idx) => `
          <tr>
            <td>${escapeHtml(t.index || idx + 1)}</td>
            <td>${escapeHtml(t.ts || "")}</td>
            <td>${escapeHtml(t.from_state || "")}</td>
            <td><strong>${escapeHtml(t.to_state || "")}</strong></td>
            <td>${escapeHtml(t.reason || "")}</td>
            <td>${escapeHtml(formatMs(t.elapsed_ms || 0))}</td>
          </tr>`
      )
      .join("");
  }
}

function applyEvent(event, options = {}) {
  const { liveTick = true, animateWires = true } = options;
  const ts = event.ts || null;
  const elapsed = event.elapsed_ms !== undefined ? event.elapsed_ms : null;

  switch (event.type) {
    case "run_started":
      stopReplayTimers();
      resetVisualState();
      mcState.query = event.query || "";
      mcState.provider = event.provider || "ollama";
      mcState.model = event.model || "";
      mcState.status = "RUNNING";
      mcState.activeTasks = 1;
      mcState.factoryPhaseLabel = "İstek alındı, ajan motoru başlatılıyor";
      if (liveTick) startClock();
      if (animateWires) {
        startFactoryLoop();
        fireWireBurst("source->loop", {
          direction: "forward",
          color: "#38bdf8",
          durationMs: 480,
          targetEl: el.nodeAgentLoop,
          label: "Web Arayüzü ━━●━━▶ AGENT LOOP",
        }, 3, 95);
      }
      appendLog("SYS", "tag-state", `Yeni çalışma başladı: "${mcState.query}" (${mcState.provider} / ${mcState.model})`, ts, elapsed);
      break;
    case "start":
      mcState.query = event.query || mcState.query;
      mcState.provider = event.provider || mcState.provider;
      mcState.model = event.model || mcState.model;
      mcState.status = "RUNNING";
      mcState.activeTasks = 1;
      if (animateWires && !mcState.factoryInterval) startFactoryLoop();
      appendLog("SYS", "tag-state", `Oturum: ${event.session_id} • Maks. ${event.max_steps} adım`, ts, elapsed);
      break;
    case "mode_detected":
      mcState.mode = event.mode_name || event.mode || mcState.mode;
      mcState.factoryPhaseLabel = `${mcState.mode} • ${event.reason || ""}`;
      appendLog(
        "AUTO",
        "tag-llm",
        `Mod otomatik seçildi: ${event.mode_name || event.mode} — ${event.reason || ""}`,
        ts,
        elapsed
      );
      break;
    case "state_change":
      mcState.fsmState = event.to_state;
      mcState.visitedStates.add(event.to_state);
      mcState.transitions.push(event);
      mcState.factoryPhaseLabel = event.reason || event.to_state;
      mcState.phaseStartMs = performance.now();
      el.archLiveLine.textContent = `${event.from_state} ──▶ ${event.to_state}  •  ${event.reason}  (${formatMs(event.elapsed_ms)})`;
      appendLog("STATE", event.to_state === "ERROR" ? "tag-err" : "tag-state", `${event.from_state} → ${event.to_state} | ${event.reason}`, ts, elapsed);
      if (animateWires && event.to_state === "PLANNING") {
        mcState.activeToolKey = null;
        pingNode(el.nodeAgentLoop);
        el.archEdgePill.textContent = `AGENT LOOP • ${event.reason}`;
      }
      break;
    case "llm_step":
      mcState.llmTurns += 1;
      mcState.mode = event.mode || mcState.mode;
      mcState.llmMetrics.push(event);
      appendLog("LLM", "tag-llm", `Turn ${mcState.llmTurns}: ${event.decision} (${event.mode}, ${formatMs(event.duration_ms)}, araç: ${event.tool_count})`, ts, elapsed);
      if (animateWires) pingNode(el.nodeAgentLoop);
      break;
    case "fallback":
      mcState.mode = "react";
      appendLog("WARN", "tag-warn", event.message, ts, elapsed);
      if (animateWires) {
        fireWirePulse("loop->guardrails", {
          direction: "forward",
          color: "#a855f7",
          durationMs: 420,
          targetEl: el.nodeGuardrails,
          label: "AGENT LOOP ━━●━━▶ ReAct Fallback",
        });
      }
      break;
    case "tool_call": {
      const gKey = toolGroupKey(event.tool);
      mcState.toolCounts[gKey] = (mcState.toolCounts[gKey] || 0) + 1;
      mcState.toolStatus[gKey] = "running";
      mcState.toolRecords.push({
        step: event.step,
        tool: event.tool,
        args: event.args,
        ok: null,
        summary: "Çalışıyor...",
        duration_ms: undefined,
        raw_output: undefined,
      });
      appendLog("TOOL", "tag-tool", `Çalıştırılıyor: ${event.tool}(${JSON.stringify(event.args || {})})`, ts, elapsed);
      if (animateWires) {
        mcState.activeToolKey = gKey;
        mcState.phaseStartMs = performance.now();
        const card = document.querySelector(`.tool-card[data-toolcard="${gKey}"]`);
        fireWireBurst(`loop->${gKey}`, {
          direction: "forward",
          color: "#22d3ee",
          durationMs: 480,
          targetEl: card,
          keepActive: true,
          label: `AGENT LOOP ━━●━━▶ ${TOOL_LABELS[gKey] || event.tool}`,
        }, 2, 110);
      }
      break;
    }
    case "tool_result": {
      const gKey = toolGroupKey(event.tool);
      mcState.toolStatus[gKey] = event.ok ? "ok" : "error";
      if (mcState.activeToolKey === gKey) mcState.activeToolKey = null;
      const pending = [...mcState.toolRecords].reverse().find((r) => r.tool === event.tool && r.ok === null);
      if (pending) {
        pending.ok = event.ok;
        pending.summary = event.summary;
        pending.duration_ms = event.duration_ms;
        pending.raw_output = event.raw_output;
      } else {
        mcState.toolCounts[gKey] = (mcState.toolCounts[gKey] || 0) + 1;
        mcState.toolRecords.push({
          step: event.step,
          tool: event.tool,
          args: event.args || {},
          ok: event.ok,
          summary: event.summary,
          duration_ms: event.duration_ms,
          raw_output: event.raw_output,
        });
      }
      if (Array.isArray(event.sources_added)) {
        mcState.sourcesCount += event.sources_added.length;
      }
      appendLog("TOOL", event.ok ? "tag-tool" : "tag-warn", `${event.tool} → ${event.summary} (${formatMs(event.duration_ms || 0)})`, ts, elapsed);
      if (animateWires) {
        fireWireBurst(`loop->${gKey}`, {
          direction: "reverse",
          color: event.ok ? "#10b981" : "#f59e0b",
          durationMs: 480,
          targetEl: el.nodeAgentLoop,
          isError: !event.ok,
          label: `${TOOL_LABELS[gKey] || event.tool} ━━●━━▶ AGENT LOOP`,
        }, 3, 90);
      }
      break;
    }
    case "failure_recorded": {
      const f = event.failure;
      if (f) {
        if (f.guardrail_blocked) mcState.guardrailsBlocked += 1;
        mcState.failures.push({ ...f });
        appendLog(
          f.guardrail_blocked ? "GUARD" : "FAIL",
          f.guardrail_blocked ? "tag-warn" : "tag-err",
          `${f.tool}: ${f.error}`,
          f.ts || ts,
          f.elapsed_ms ?? elapsed
        );
        if (animateWires && f.guardrail_blocked) {
          fireWirePulse("loop->guardrails", {
            direction: "forward",
            color: "#f59e0b",
            durationMs: 460,
            targetEl: el.nodeGuardrails,
            isError: true,
            label: "AGENT LOOP ━━●━━▶ GUARDRAILS (BLOCKED)",
          });
        }
      }
      break;
    }
    case "failure_recovered": {
      const f = event.failure;
      if (f) {
        const existing = mcState.failures.find((item) => item.index === f.index);
        if (existing) {
          existing.status = "RECOVERED";
          existing.reaction = f.reaction;
        }
        const gKey = toolGroupKey(f.tool);
        if (mcState.toolStatus[gKey] === "error") mcState.toolStatus[gKey] = "recovered";
        appendLog("RECOV", "tag-save", `${f.tool} kurtarıldı → ${f.reaction}`, ts, elapsed);
        if (animateWires) {
          fireWirePulse(f.guardrail_blocked ? "loop->guardrails" : `loop->${gKey}`, {
            direction: "reverse",
            color: "#10b981",
            durationMs: 460,
            targetEl: el.nodeAgentLoop,
            label: `RECOVERED ━━●━━▶ AGENT LOOP`,
          });
        }
      }
      break;
    }
    case "saved":
      if (event.report) {
        appendLog("SAVE", "tag-save", `Rapor kaydedildi: ${event.report.filename}`, ts, elapsed);
        fetchReportsDropdown();
        if (animateWires) {
          const card = document.querySelector('.tool-card[data-toolcard="save_report"]');
          fireWirePulse("loop->save_report", {
            direction: "forward",
            color: "#10b981",
            durationMs: 480,
            targetEl: card,
            label: "AGENT LOOP ━━●━━▶ Report Writer",
          });
        }
      }
      break;
    case "done": {
      const t = event.telemetry || {};
      mcState.status = "COMPLETED";
      mcState.fsmState = "COMPLETED";
      mcState.visitedStates.add("COMPLETED");
      mcState.activeTasks = 0;
      mcState.sourcesCount = (event.sources || []).length;
      if (t.guardrails_blocked !== undefined) mcState.guardrailsBlocked = t.guardrails_blocked;
      if (Array.isArray(t.failures)) mcState.failures = t.failures;
      stopClock(t.total_duration_ms ?? null);
      el.archLiveLine.textContent =
        `✓ Tamamlandı • ${t.llm_calls || mcState.llmTurns} turn • ${t.tool_calls || mcState.toolRecords.length} araç • ${mcState.sourcesCount} kaynak • ${formatMs(t.total_duration_ms || 0)}`;
      appendLog("DONE", "tag-done", el.archLiveLine.textContent, ts, t.total_duration_ms ?? elapsed);
      if (animateWires) {
        const deliv = document.querySelector('.tool-card[data-toolcard="delivery"]');
        fireWireBurst("loop->delivery", {
          direction: "forward",
          color: "#10b981",
          durationMs: 520,
          targetEl: deliv,
          label: "AGENT LOOP ━━●━━▶ Delivery",
        }, 3, 95);
        setTimeout(() => {
          fireWireBurst("source->loop", {
            direction: "reverse",
            color: "#10b981",
            durationMs: 500,
            targetEl: el.nodeSource,
            label: "AGENT LOOP ━━●━━▶ Web Arayüzü (TESLİM)",
          }, 2, 110);
          stopFactoryLoop(true, "done", `TAMAMLANDI (${formatMs(t.total_duration_ms || 0)}) — Makine durdu`);
        }, 380);
      } else {
        stopFactoryLoop(true, "done", `TAMAMLANDI (${formatMs(t.total_duration_ms || 0)}) — Makine durdu`);
      }
      fetchHostInfo();
      fetchReportsDropdown();
      break;
    }
    case "cancelled":
      mcState.status = "CANCELLED";
      mcState.fsmState = "CANCELLED";
      mcState.activeTasks = 0;
      stopClock();
      stopFactoryLoop(true, "error", "İPTAL EDİLDİ — Makine durduruldu");
      appendLog("STOP", "tag-warn", event.message || "Durduruldu.", ts, elapsed);
      break;
    case "error":
      mcState.status = "ERROR";
      mcState.fsmState = "ERROR";
      mcState.activeTasks = 0;
      stopClock();
      stopFactoryLoop(true, "error", `HATA — ${event.message || "Makine durduruldu"}`);
      appendLog("ERR", "tag-err", event.message || "Hata oluştu.", ts, elapsed);
      break;
    default:
      break;
  }
  renderAll();
}

function hydrateSnapshot(snap) {
  if (!snap) return;
  resetVisualState();
  if (!snap.run_id && (!snap.events || !snap.events.length)) {
    renderAll();
    return;
  }
  mcState.query = snap.query || "";
  mcState.provider = snap.provider || "ollama";
  mcState.model = snap.model || "";
  (snap.events || []).forEach((ev) => applyEvent(ev, { liveTick: false, animateWires: false }));
  // Kullanilan kablolari isaretle
  Object.keys(mcState.toolCounts).forEach((k) => mcState.usedWires.add(`loop->${k}`));
  mcState.usedWires.add("source->loop");
  if (mcState.guardrailsBlocked > 0) mcState.usedWires.add("loop->guardrails");
  if (mcState.fsmState === "COMPLETED") mcState.usedWires.add("loop->delivery");
  drawArchitectureWires();

  // Eger snapshot aninda calisan bir arastirma varsa fabrikayi hemen dondurmeye basla!
  const isActiveRun =
    snap.status && !["IDLE", "COMPLETED", "ERROR", "CANCELLED"].includes(snap.status);
  if (isActiveRun) {
    startClock();
    startFactoryLoop();
  }
}

function buildChronologicalEvents(report) {
  const tel = report.telemetry || {};
  const steps = report.steps || [];
  const llmMetrics = tel.llm_metrics || [];
  const failures = tel.failures || [];
  const query = report.title || report.query || "Kayıtlı Rapor";
  const provider = report.provider || tel.provider || "ollama";
  const model = report.model || tel.model || "";

  const timeline = [
    {
      type: "run_started",
      query,
      provider,
      model,
      elapsed_ms: 0,
    },
  ];

  // Adim numaralarini sirala ve gercek kronolojik akisla birlestir
  const stepNums = new Set();
  llmMetrics.forEach((m) => stepNums.add(Number(m.step) || 1));
  steps.forEach((s) => stepNums.add(Number(s.step) || 1));
  failures.forEach((f) => stepNums.add(Number(f.step) || 1));
  const sortedSteps = [...stepNums].sort((a, b) => a - b);

  if (sortedSteps.length > 0) {
    sortedSteps.forEach((stepNum) => {
      timeline.push({
        type: "state_change",
        from_state: stepNum === sortedSteps[0] ? "IDLE" : "READING",
        to_state: "PLANNING",
        reason: `Adım ${stepNum}: Sıradaki eylem planlanıyor`,
        step: stepNum,
        elapsed_ms: 0,
      });
      llmMetrics
        .filter((m) => (Number(m.step) || 1) === stepNum)
        .forEach((m) => timeline.push({ type: "llm_step", ...m }));

      steps
        .filter((s) => (Number(s.step) || 1) === stepNum)
        .forEach((s) => {
          const targetState =
            s.tool === "web_search" || s.tool === "search_wikipedia"
              ? "SEARCHING"
              : s.tool === "save_report"
                ? "SAVING"
                : "READING";
          timeline.push({
            type: "state_change",
            from_state: "PLANNING",
            to_state: targetState,
            reason: `${s.tool} çalıştırılıyor`,
            step: stepNum,
            elapsed_ms: 0,
          });
          timeline.push({ type: "tool_call", step: s.step, tool: s.tool, args: s.args });
          timeline.push({ type: "tool_result", ...s });
        });

      failures
        .filter((f) => (Number(f.step) || 1) === stepNum)
        .forEach((f) => {
          timeline.push({ type: "failure_recorded", failure: f });
          if (f.status === "RECOVERED") {
            timeline.push({ type: "failure_recovered", failure: f });
          }
        });
    });
  }

  timeline.push({
    type: "state_change",
    from_state: "PLANNING",
    to_state: "SYNTHESIZING",
    reason: "Nihai rapor oluşturuldu",
    step: sortedSteps[sortedSteps.length - 1] || 1,
    elapsed_ms: tel.total_duration_ms || 0,
  });
  timeline.push({
    type: "state_change",
    from_state: "SYNTHESIZING",
    to_state: "SAVING",
    reason: "Rapor ve oturum kaydediliyor",
    step: sortedSteps[sortedSteps.length - 1] || 1,
    elapsed_ms: tel.total_duration_ms || 0,
  });
  timeline.push({
    type: "state_change",
    from_state: "SAVING",
    to_state: "COMPLETED",
    reason: "Araştırma başarıyla tamamlandı",
    step: sortedSteps[sortedSteps.length - 1] || 1,
    elapsed_ms: tel.total_duration_ms || 0,
  });
  timeline.push({
    type: "done",
    sources: report.sources || [],
    telemetry: { ...tel, total_duration_ms: tel.total_duration_ms || 0, tool_calls: steps.length },
  });
  return timeline;
}

function loadReportIntoView(report, animate = false) {
  stopReplayTimers();
  stopClock();
  resetVisualState();
  const tel = report.telemetry || {};
  mcState.selectedReport = report;
  mcState.query = report.title || report.query || "Kayıtlı Rapor";
  mcState.provider = report.provider || tel.provider || "ollama";
  mcState.model = report.model || tel.model || "";
  mcState.mode = tel.react_fallback_used ? "react" : "native";

  const timeline = buildChronologicalEvents(report);

  if (!animate) {
    timeline.forEach((ev) => applyEvent(ev, { liveTick: false, animateWires: false }));
    stopClock(tel.total_duration_ms || 0);
    Object.keys(mcState.toolCounts).forEach((k) => mcState.usedWires.add(`loop->${k}`));
    mcState.usedWires.add("source->loop");
    if (mcState.guardrailsBlocked > 0) mcState.usedWires.add("loop->guardrails");
    mcState.usedWires.add("loop->delivery");
    drawArchitectureWires();
    return;
  }

  setReplayButtonState(true);
  const speed = Number(el.replaySpeed.value || 2);
  const stepDelay = Math.max(190, Math.round(780 / speed));

  timeline.forEach((ev, idx) => {
    const id = setTimeout(() => {
      applyEvent(ev, { liveTick: false, animateWires: true });
      if (ev.type === "done") {
        stopClock(tel.total_duration_ms || 0);
        setReplayButtonState(false);
      }
    }, idx * stepDelay);
    mcState.replayTimers.push(id);
  });
}

async function fetchHostInfo() {
  try {
    const res = await fetch("/api/machine");
    const d = await res.json();
    const min = Math.floor((d.uptime_seconds || 0) / 60);
    el.archHostInfo.textContent =
      `Python ${d.python_version} • ${d.cpu_count} CPU • DB ${d.db_size_kb} KB • ${d.saved_reports} rapor • ${min}dk açık`;
  } catch {
    el.archHostInfo.textContent = "Sistem bilgisi alınamadı";
  }
}

async function fetchReportsDropdown() {
  try {
    const res = await fetch("/api/reports");
    const data = await res.json();
    mcState.reportsCache = data.reports || [];
    const currentVal = el.runSelector.value || "__live__";
    el.runSelector.innerHTML = '<option value="__live__">● Canlı takip — En yeni çalışma</option>';
    mcState.reportsCache.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.id;
      opt.textContent = `${r.title} (${r.provider})`;
      el.runSelector.appendChild(opt);
    });
    if ([...el.runSelector.options].some((o) => o.value === currentVal)) {
      el.runSelector.value = currentVal;
    }
  } catch {
    // Sessizce gec
  }
}

function connectSSE() {
  if (mcState.eventSource) mcState.eventSource.close();
  const es = new EventSource("/api/machine/stream");
  mcState.eventSource = es;
  es.onopen = () => {
    el.sseBadge.className = "sse-pill online";
    el.sseText.textContent = "SSE Bağlı";
  };
  es.onerror = () => {
    el.sseBadge.className = "sse-pill offline";
    el.sseText.textContent = "Yeniden bağlanıyor...";
  };
  es.onmessage = (msg) => {
    let payload;
    try { payload = JSON.parse(msg.data); } catch { return; }
    // Yeni canli arastirma basladiginda (eski rapora veya Replay'e bakiyor olsan bile) OTOMATIK canli moda gec!
    if (payload.type === "run_started") {
      stopReplayTimers();
      mcState.viewMode = "live";
      mcState.selectedReport = null;
      el.runSelector.value = "__live__";
      applyEvent(payload, { liveTick: true, animateWires: true });
      return;
    }
    if (mcState.viewMode !== "live") return;
    if (payload.type === "snapshot") {
      hydrateSnapshot(payload.snapshot);
    } else {
      applyEvent(payload, { liveTick: true, animateWires: true });
    }
  };
}

// Event Listeners
el.runSelector.addEventListener("change", async () => {
  const val = el.runSelector.value;
  stopReplayTimers();
  if (val === "__live__") {
    mcState.viewMode = "live";
    mcState.selectedReport = null;
    try {
      const res = await fetch("/api/machine/latest");
      hydrateSnapshot(await res.json());
    } catch {
      resetVisualState();
    }
    return;
  }
  mcState.viewMode = "report";
  const res = await fetch(`/api/reports/${encodeURIComponent(val)}`);
  if (res.ok) {
    const data = await res.json();
    loadReportIntoView(data.report, false);
  }
});

el.replayBtn.addEventListener("click", async () => {
  if (mcState.replaying) {
    stopReplayTimers();
    showToast("Replay durduruldu.");
    return;
  }
  if (mcState.viewMode === "report" && mcState.selectedReport) {
    loadReportIntoView(mcState.selectedReport, true);
    return;
  }
  const firstId = mcState.reportsCache[0]?.id;
  if (!firstId) {
    showToast("Tekrar oynatılacak kayıtlı rapor yok.");
    return;
  }
  const res = await fetch(`/api/reports/${encodeURIComponent(firstId)}`);
  if (res.ok) {
    const data = await res.json();
    mcState.viewMode = "report";
    el.runSelector.value = firstId;
    loadReportIntoView(data.report, true);
  }
});

// Araç kartlarına tıklayınca I/O sekmesine odaklanıp filtrele
document.querySelectorAll(".tool-card[data-toolcard]").forEach((card) => {
  card.addEventListener("click", () => {
    const key = card.dataset.toolcard;
    if (key === "delivery") return;
    mcState.selectedToolFilter = mcState.selectedToolFilter === key ? null : key;
    document.querySelectorAll(".insp-tab").forEach((b) => b.classList.toggle("active", b.dataset.itab === "io"));
    document.querySelectorAll(".insp-panel").forEach((p) => p.classList.toggle("hidden", p.dataset.ipanel !== "io"));
    renderAll();
    if (mcState.selectedToolFilter) {
      showToast(`${TOOL_LABELS[key] || key} girdi/çıktıları filtrelendi.`);
    }
  });
});

document.querySelectorAll(".insp-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.itab;
    document.querySelectorAll(".insp-tab").forEach((b) => b.classList.toggle("active", b.dataset.itab === tab));
    document.querySelectorAll(".insp-panel").forEach((p) => p.classList.toggle("hidden", p.dataset.ipanel !== tab));
  });
});

el.copyLogsBtn.addEventListener("click", async () => {
  if (!mcState.logLines.length) { showToast("Kopyalanacak log yok."); return; }
  try {
    await navigator.clipboard.writeText(mcState.logLines.join("\n"));
    showToast("Loglar panoya kopyalandı.");
  } catch {
    showToast("Kopyalama başarısız.");
  }
});

window.addEventListener("resize", drawArchitectureWires);
if (typeof ResizeObserver !== "undefined" && el.archBoard) {
  new ResizeObserver(drawArchitectureWires).observe(el.archBoard);
}

(async function init() {
  renderAll();
  drawArchitectureWires();
  await Promise.all([fetchHostInfo(), fetchReportsDropdown()]);
  connectSSE();
  setTimeout(drawArchitectureWires, 120);
})();
