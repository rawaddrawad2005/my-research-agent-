"use strict";

const state = {
  modes: [],
  examplePrompts: [],
  selectedProvider: "ollama",
  providersHealth: {
    ollama: { ok: false, models: [] },
    gemini: { ok: false, models: [] },
    groq: { ok: false, models: [] },
  },
  providersMeta: [],
  settings: null,
  recommendedModels: [],
  sessionId: null,
  currentReportId: null,
  currentMarkdown: "",
  currentRunId: null,
  running: false,
  abortController: null,
};

const el = {
  providerBadge: document.getElementById("provider-badge"),
  providerStatusText: document.getElementById("provider-status-text"),
  providerWarning: document.getElementById("provider-warning"),
  providerWarningTitle: document.getElementById("provider-warning-title"),
  providerWarningText: document.getElementById("provider-warning-text"),
  providerQuickCmd: document.getElementById("provider-quick-cmd"),
  providerCopyCmdBtn: document.getElementById("provider-copy-cmd-btn"),
  refreshHealthBtn: document.getElementById("refresh-health-btn"),
  providerSelect: document.getElementById("provider-select"),
  modelSelect: document.getElementById("model-select"),
  maxStepsSelect: document.getElementById("max-steps-select"),
  autoModeBadge: document.getElementById("auto-mode-badge"),
  exampleChips: document.getElementById("example-chips"),
  queryInput: document.getElementById("query-input"),
  startBtn: document.getElementById("start-btn"),
  stopBtn: document.getElementById("stop-btn"),
  newResearchBtn: document.getElementById("new-research-btn"),
  sessionIndicator: document.getElementById("session-indicator"),
  reportsList: document.getElementById("reports-list"),
  reportCount: document.getElementById("report-count"),
  liveStatusStrip: document.getElementById("live-status-strip"),
  stripText: document.getElementById("strip-text"),
  reportSection: document.getElementById("report-section"),
  reportTitle: document.getElementById("report-title"),
  reportMeta: document.getElementById("report-meta"),
  reportContent: document.getElementById("report-content"),
  sourcesBar: document.getElementById("sources-bar"),
  sourcesChips: document.getElementById("sources-chips"),
  copyMdBtn: document.getElementById("copy-md-btn"),
  downloadMdBtn: document.getElementById("download-md-btn"),
  downloadHtmlBtn: document.getElementById("download-html-btn"),
  followupSection: document.getElementById("followup-section"),
  followupInput: document.getElementById("followup-input"),
  followupBtn: document.getElementById("followup-btn"),
  setupHelpBtn: document.getElementById("setup-help-btn"),
  openSetupFromBanner: document.getElementById("open-setup-from-banner"),
  setupModal: document.getElementById("setup-modal"),
  closeModalBtn: document.getElementById("close-modal-btn"),
  recommendedModelsList: document.getElementById("recommended-models-list"),
  geminiKeyInput: document.getElementById("gemini-key-input"),
  geminiKeyStatus: document.getElementById("gemini-key-status"),
  saveGeminiBtn: document.getElementById("save-gemini-btn"),
  testGeminiBtn: document.getElementById("test-gemini-btn"),
  clearGeminiBtn: document.getElementById("clear-gemini-btn"),
  geminiTestResult: document.getElementById("gemini-test-result"),
  groqKeyInput: document.getElementById("groq-key-input"),
  groqKeyStatus: document.getElementById("groq-key-status"),
  saveGroqBtn: document.getElementById("save-groq-btn"),
  testGroqBtn: document.getElementById("test-groq-btn"),
  clearGroqBtn: document.getElementById("clear-groq-btn"),
  groqTestResult: document.getElementById("groq-test-result"),
  toast: document.getElementById("toast"),
};

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeUrl(raw) {
  try {
    const u = new URL(String(raw || ""));
    if (u.protocol === "http:" || u.protocol === "https:") return u.href;
  } catch {
    return null;
  }
  return null;
}

function showToast(message) {
  el.toast.textContent = message;
  el.toast.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.toast.classList.add("hidden"), 2600);
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    showToast("Panoya kopyalandı.");
  } catch {
    showToast("Kopyalama başarısız oldu.");
  }
}

function formatDate(isoStr) {
  if (!isoStr) return "";
  try {
    return new Date(isoStr).toLocaleString("tr-TR", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return isoStr;
  }
}

function modeNameById(id) {
  const m = state.modes.find((item) => item.id === id);
  return m ? m.name : id;
}

function providerLabel(id) {
  if (id === "gemini") return "Gemini";
  if (id === "groq") return "Groq";
  return "Ollama";
}

function setStrip(text, kind = "running") {
  el.liveStatusStrip.classList.remove("hidden", "is-done", "is-error");
  if (kind === "done") el.liveStatusStrip.classList.add("is-done");
  else if (kind === "error") el.liveStatusStrip.classList.add("is-error");
  el.stripText.textContent = text;
}

function renderInlineMd(text) {
  let s = escapeHtml(text);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_m, label, rawHref) => {
    const valid = safeUrl(rawHref.replace(/&amp;/g, "&"));
    if (!valid) return label;
    return `<a href="${escapeHtml(valid)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  return s;
}

function renderMarkdown(md) {
  const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inCode = false, codeBuf = [], inUl = false, inOl = false, tableRows = [];

  const closeLists = () => {
    if (inUl) { out.push("</ul>"); inUl = false; }
    if (inOl) { out.push("</ol>"); inOl = false; }
  };
  const flushTable = () => {
    if (!tableRows.length) return;
    out.push('<div class="table-wrap"><table>');
    out.push("<thead><tr>" + tableRows[0].map((c) => `<th>${renderInlineMd(c)}</th>`).join("") + "</tr></thead>");
    let body = tableRows.slice(1);
    if (body.length && body[0].every((c) => /^:?-{2,}:?$/.test(c.trim()))) body = body.slice(1);
    if (body.length) {
      out.push("<tbody>");
      for (const row of body) out.push("<tr>" + row.map((c) => `<td>${renderInlineMd(c)}</td>`).join("") + "</tr>");
      out.push("</tbody>");
    }
    out.push("</table></div>");
    tableRows = [];
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (trimmed.startsWith("```")) {
      closeLists(); flushTable();
      if (!inCode) { inCode = true; codeBuf = []; }
      else { out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`); inCode = false; }
      continue;
    }
    if (inCode) { codeBuf.push(line); continue; }
    if (trimmed.startsWith("|") && trimmed.endsWith("|") && trimmed.slice(1, -1).includes("|")) {
      closeLists(); tableRows.push(trimmed.slice(1, -1).split("|").map((c) => c.trim())); continue;
    } else if (tableRows.length) flushTable();
    if (!trimmed) { closeLists(); continue; }
    if (/^(-{3,}|\*{3,})$/.test(trimmed)) { closeLists(); out.push("<hr />"); continue; }
    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (heading) { closeLists(); out.push(`<h${heading[1].length}>${renderInlineMd(heading[2])}</h${heading[1].length}>`); continue; }
    if (trimmed.startsWith("> ")) { closeLists(); out.push(`<blockquote>${renderInlineMd(trimmed.slice(2))}</blockquote>`); continue; }
    const ul = trimmed.match(/^[-*]\s+(.+)$/);
    if (ul) {
      if (inOl) { out.push("</ol>"); inOl = false; }
      if (!inUl) { out.push("<ul>"); inUl = true; }
      out.push(`<li>${renderInlineMd(ul[1])}</li>`);
      continue;
    }
    const ol = trimmed.match(/^\d+\.\s+(.+)$/);
    if (ol) {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (!inOl) { out.push("<ol>"); inOl = true; }
      out.push(`<li>${renderInlineMd(ol[1])}</li>`);
      continue;
    }
    closeLists();
    out.push(`<p>${renderInlineMd(trimmed)}</p>`);
  }
  closeLists(); flushTable();
  if (inCode) out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
  return out.join("\n");
}

function renderExamples() {
  el.exampleChips.innerHTML = "";
  const prompts = state.examplePrompts || [];
  for (const prompt of prompts) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    chip.textContent = prompt;
    chip.addEventListener("click", () => {
      el.queryInput.value = prompt;
      el.queryInput.focus();
    });
    el.exampleChips.appendChild(chip);
  }
}

function renderRecommendedModels() {
  el.recommendedModelsList.innerHTML = "";
  for (const m of state.recommendedModels) {
    const wrap = document.createElement("div");
    wrap.innerHTML = `
      <div class="cmd-label">${escapeHtml(m.label)} • ${escapeHtml(m.ram)}</div>
      <div class="cmd-box">
        <code>${escapeHtml(m.command)}</code>
        <button class="btn btn-sm btn-ghost copy-cmd-btn" data-copy="${escapeHtml(m.command)}" type="button">Kopyala</button>
      </div>
    `;
    el.recommendedModelsList.appendChild(wrap);
  }
}

function updateKeyStatusBadges() {
  const s = state.settings || {};
  const g = s.gemini || {};
  const q = s.groq || {};
  el.geminiKeyStatus.textContent = g.configured ? `Kayıtlı (${g.masked_key})` : "Girilmemiş";
  el.geminiKeyStatus.className = g.configured ? "key-pill saved" : "key-pill";
  el.groqKeyStatus.textContent = q.configured ? `Kayıtlı (${q.masked_key})` : "Girilmemiş";
  el.groqKeyStatus.className = q.configured ? "key-pill saved" : "key-pill";
}

function renderSelectedProviderState() {
  const p = state.selectedProvider;
  const info = state.providersHealth[p] || { ok: false, models: [] };
  const models = info.models || [];
  el.providerSelect.value = p;
  el.modelSelect.innerHTML = "";

  if (models.length > 0) {
    for (const name of models) {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      el.modelSelect.appendChild(opt);
    }
    const meta = state.providersMeta.find((item) => item.id === p);
    const preferred =
      (p === "gemini" && state.settings?.gemini?.model) ||
      (p === "groq" && state.settings?.groq?.model) ||
      meta?.default_model;
    if (preferred && models.includes(preferred)) el.modelSelect.value = preferred;
  } else {
    const opt = document.createElement("option");
    opt.value = p === "gemini" ? "gemini-3.5-flash-lite" : p === "groq" ? "llama-3.3-70b-versatile" : "qwen2.5:7b";
    opt.textContent = `${opt.value} (hazır değil)`;
    el.modelSelect.appendChild(opt);
  }

  el.providerQuickCmd.classList.add("hidden");
  el.providerCopyCmdBtn.classList.add("hidden");

  if (p === "ollama") {
    if (info.ok && models.length > 0) {
      el.providerBadge.className = "status-badge status-online";
      el.providerStatusText.textContent = `Ollama bağlı (${models.length} model)`;
      el.providerWarning.classList.add("hidden");
    } else if (info.ok) {
      el.providerBadge.className = "status-badge status-warning";
      el.providerStatusText.textContent = "Ollama bağlı (model yok)";
      el.providerWarningTitle.textContent = "Henüz indirilmiş bir Ollama modeli bulunamadı";
      el.providerWarningText.textContent = "Terminalde model indirebilir veya ücretsiz Gemini / Groq API ekleyebilirsin.";
      el.providerQuickCmd.textContent = "ollama pull qwen2.5:7b";
      el.providerCopyCmdBtn.dataset.copy = "ollama pull qwen2.5:7b";
      el.providerQuickCmd.classList.remove("hidden");
      el.providerCopyCmdBtn.classList.remove("hidden");
      el.providerWarning.classList.remove("hidden");
    } else {
      el.providerBadge.className = "status-badge status-offline";
      el.providerStatusText.textContent = "Ollama çevrimdışı";
      el.providerWarningTitle.textContent = "Ollama sunucusuna bağlanılamadı";
      el.providerWarningText.textContent = info.error || "Ollama'yı başlatın veya Ayarlar'dan ücretsiz Gemini / Groq API anahtarı girin.";
      el.providerQuickCmd.textContent = "ollama serve";
      el.providerCopyCmdBtn.dataset.copy = "ollama serve";
      el.providerQuickCmd.classList.remove("hidden");
      el.providerCopyCmdBtn.classList.remove("hidden");
      el.providerWarning.classList.remove("hidden");
    }
    return;
  }

  if (info.ok) {
    el.providerBadge.className = "status-badge status-online";
    el.providerStatusText.textContent = `${providerLabel(p)} hazır (${info.masked_key || "API"})`;
    el.providerWarning.classList.add("hidden");
  } else {
    el.providerBadge.className = "status-badge status-warning";
    el.providerStatusText.textContent = `${providerLabel(p)} API anahtarı gerekli`;
    el.providerWarningTitle.textContent = `${providerLabel(p)} için ücretsiz API anahtarı ekle`;
    el.providerWarningText.textContent = info.error || "Devam etmek için 'Ayarları Aç' butonuna tıklayıp API anahtarını gir.";
    el.providerWarning.classList.remove("hidden");
  }
}

async function fetchHealth(keepSelectedProvider = false) {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    state.providersHealth = {
      ollama: data.ollama || { ok: false, models: [] },
      gemini: data.gemini || { ok: false, models: [] },
      groq: data.groq || { ok: false, models: [] },
    };
    state.providersMeta = data.providers || [];
    state.settings = data.settings || null;
    state.recommendedModels = data.recommended_models || [];
    if (!keepSelectedProvider && data.default_provider) state.selectedProvider = data.default_provider;
    if (data.max_steps) {
      const opt = Array.from(el.maxStepsSelect.options).find((o) => Number(o.value) === Number(data.max_steps));
      if (opt) el.maxStepsSelect.value = opt.value;
    }
    renderRecommendedModels();
    updateKeyStatusBadges();
    renderSelectedProviderState();
  } catch {
    el.providerBadge.className = "status-badge status-offline";
    el.providerStatusText.textContent = "Sunucu kontrol hatası";
  }
}

async function fetchModes() {
  const res = await fetch("/api/modes");
  const data = await res.json();
  state.modes = data.modes || [];
  state.examplePrompts = data.example_prompts || [];
  renderExamples();
}

async function fetchReports() {
  const res = await fetch("/api/reports");
  const data = await res.json();
  const reports = data.reports || [];
  el.reportCount.textContent = String(reports.length);
  el.reportsList.innerHTML = "";
  if (!reports.length) {
    el.reportsList.innerHTML = '<p class="empty-hint">Henüz kaydedilmiş rapor yok.</p>';
    return;
  }
  for (const r of reports) {
    const item = document.createElement("div");
    item.className = "report-item" + (r.id === state.currentReportId ? " active" : "");
    item.innerHTML = `
      <div class="report-item-top">
        <div class="report-item-title">${escapeHtml(r.title)}</div>
        <button class="report-delete-btn" type="button" title="Raporu sil">✕</button>
      </div>
      <div class="report-item-meta">
        <span class="provider-tag">${escapeHtml(providerLabel(r.provider))}</span>
        <span class="mode-tag">${escapeHtml(modeNameById(r.mode))}</span>
        <span>${escapeHtml(formatDate(r.created_at))}</span>
      </div>
    `;
    item.addEventListener("click", (ev) => {
      if (ev.target.closest(".report-delete-btn")) return;
      openReport(r.id);
    });
    item.querySelector(".report-delete-btn").addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!confirm("Bu raporu silmek istediğine emin misin?")) return;
      const delRes = await fetch(`/api/reports/${encodeURIComponent(r.id)}`, { method: "DELETE" });
      if (delRes.ok) {
        if (state.currentReportId === r.id) resetWorkspace();
        showToast("Rapor silindi.");
        fetchReports();
      }
    });
    el.reportsList.appendChild(item);
  }
}

async function openReport(reportId) {
  const res = await fetch(`/api/reports/${encodeURIComponent(reportId)}`);
  if (!res.ok) { showToast("Rapor yüklenemedi."); return; }
  const data = await res.json();
  const r = data.report;
  state.currentReportId = r.id;
  state.currentMarkdown = r.content_md || "";
  state.sessionId = null;
  el.sessionIndicator.classList.add("hidden");
  el.liveStatusStrip.classList.add("hidden");
  renderReportView(r.title, r.content_md, r.sources || [], r.mode, r.provider, r.model, r.created_at);
  el.followupSection.classList.add("hidden");
  fetchReports();
}

function renderReportView(title, markdown, sources, mode, provider, model, createdAt) {
  el.reportSection.classList.remove("hidden");
  el.reportTitle.textContent = title || "Araştırma Raporu";
  const parts = [];
  if (mode) parts.push(`Mod: ${modeNameById(mode)}`);
  if (provider) parts.push(`Sağlayıcı: ${providerLabel(provider)}`);
  if (model) parts.push(`Model: ${model}`);
  if (createdAt) parts.push(formatDate(createdAt));
  el.reportMeta.textContent = parts.join(" • ");
  el.reportContent.innerHTML = renderMarkdown(markdown);

  el.sourcesChips.innerHTML = "";
  if (sources && sources.length) {
    el.sourcesBar.classList.remove("hidden");
    for (const s of sources) {
      const valid = safeUrl(s.url);
      if (!valid) continue;
      const a = document.createElement("a");
      a.className = "source-chip";
      a.href = valid;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = s.title || s.url;
      a.title = valid;
      el.sourcesChips.appendChild(a);
    }
  } else {
    el.sourcesBar.classList.add("hidden");
  }
}

function setRunningUI(isRunning) {
  state.running = isRunning;
  el.startBtn.disabled = isRunning;
  el.followupBtn.disabled = isRunning;
  el.stopBtn.classList.toggle("hidden", !isRunning);
}

function resetWorkspace() {
  if (state.running && state.abortController) state.abortController.abort();
  state.sessionId = null;
  state.currentReportId = null;
  state.currentMarkdown = "";
  el.queryInput.value = "";
  el.followupInput.value = "";
  el.sessionIndicator.classList.add("hidden");
  el.liveStatusStrip.classList.add("hidden");
  el.autoModeBadge.textContent = "✨ Otomatik Mod";
  el.autoModeBadge.classList.remove("detected");
  el.reportSection.classList.add("hidden");
  el.followupSection.classList.add("hidden");
  fetchReports();
  el.queryInput.focus();
}

async function runResearch(query, isFollowup = false) {
  const cleanQuery = String(query || "").trim();
  if (!cleanQuery || state.running) return;

  if (!isFollowup) {
    state.sessionId = null;
    state.currentReportId = null;
    state.currentMarkdown = "";
    el.reportSection.classList.add("hidden");
    el.followupSection.classList.add("hidden");
  }

  setStrip("Ajan başlatılıyor...", "running");
  setRunningUI(true);
  const controller = new AbortController();
  state.abortController = controller;

  try {
    const res = await fetch("/api/research/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: cleanQuery,
        mode: "auto",
        provider: state.selectedProvider,
        model: el.modelSelect.value,
        max_steps: Number(el.maxStepsSelect.value || 8),
        session_id: isFollowup ? state.sessionId : null,
      }),
      signal: controller.signal,
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.error || `HTTP ${res.status}`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        const line = frame.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        let event;
        try { event = JSON.parse(line.slice(6)); } catch { continue; }
        handleStreamEvent(event);
      }
    }
  } catch (err) {
    if (err.name === "AbortError") setStrip("Araştırma durduruldu.", "error");
    else setStrip(`Hata: ${err.message}`, "error");
  } finally {
    setRunningUI(false);
    state.currentRunId = null;
    state.abortController = null;
  }
}

function handleStreamEvent(event) {
  switch (event.type) {
    case "run":
      state.currentRunId = event.run_id;
      break;
    case "start":
      state.sessionId = event.session_id;
      el.sessionIndicator.textContent = `Oturum: ${event.session_id}`;
      el.sessionIndicator.classList.remove("hidden");
      setStrip(`${providerLabel(event.provider)} • ${event.model} başlatıldı`, "running");
      break;
    case "mode_detected":
      el.autoModeBadge.textContent = `✨ Mod: ${event.mode_name || event.mode}`;
      el.autoModeBadge.classList.add("detected");
      setStrip(`${event.mode_name || event.mode} • ${event.reason || "Otomatik seçildi"}`, "running");
      break;
    case "state_change":
      setStrip(`${event.to_state} • ${event.reason}`, event.to_state === "ERROR" ? "error" : "running");
      break;
    case "tool_call":
      setStrip(`Adım ${event.step}: ${event.tool} çalıştırılıyor...`, "running");
      break;
    case "fallback":
      setStrip(event.message, "running");
      break;
    case "done": {
      const t = event.telemetry || {};
      const secs = ((t.total_duration_ms || 0) / 1000).toFixed(1);
      setStrip(`Tamamlandı (${secs}s • ${t.tool_calls || 0} araç • ${(event.sources || []).length} kaynak)`, "done");
      state.currentMarkdown = event.answer || "";
      if (event.report) {
        state.currentReportId = event.report.id;
        renderReportView(
          event.report.title,
          event.answer,
          event.sources || [],
          event.report.mode,
          event.report.provider || event.provider,
          event.report.model,
          event.report.created_at
        );
      } else {
        renderReportView(
          "Araştırma Yanıtı",
          event.answer,
          event.sources || [],
          event.mode,
          event.provider,
          event.model,
          new Date().toISOString()
        );
      }
      el.followupSection.classList.remove("hidden");
      el.followupInput.value = "";
      fetchReports();
      break;
    }
    case "cancelled":
      setStrip(event.message || "Araştırma durduruldu.", "error");
      break;
    case "error":
      setStrip(event.message || "Hata oluştu.", "error");
      break;
    default:
      break;
  }
}

async function stopActiveRun() {
  if (state.currentRunId) {
    try { await fetch(`/api/research/${encodeURIComponent(state.currentRunId)}/stop`, { method: "POST" }); } catch {}
  }
  if (state.abortController) state.abortController.abort();
}

function switchModalTab(tabName) {
  document.querySelectorAll(".modal-tab").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tabName));
  document.querySelectorAll(".tab-panel").forEach((panel) => panel.classList.toggle("hidden", panel.dataset.panel !== tabName));
}
function openModal(preferredTab) {
  switchModalTab(preferredTab || (state.selectedProvider === "ollama" ? "gemini" : state.selectedProvider));
  el.setupModal.classList.remove("hidden");
}
const closeModal = () => el.setupModal.classList.add("hidden");

async function saveProviderKey(provider, inputEl, resultEl, clearFlag = false) {
  const keyVal = inputEl.value.trim();
  const payload = { default_provider: provider };
  if (clearFlag) payload[`clear_${provider}_key`] = true;
  else if (keyVal) payload[`${provider}_api_key`] = keyVal;

  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    resultEl.textContent = data.error || "Ayar kaydedilemedi.";
    resultEl.className = "test-result err";
    resultEl.classList.remove("hidden");
    return;
  }
  inputEl.value = "";
  state.selectedProvider = provider;
  await fetchHealth(true);
  showToast(clearFlag ? `${providerLabel(provider)} anahtarı silindi.` : `${providerLabel(provider)} ayarları kaydedildi!`);
  resultEl.textContent = clearFlag ? "API anahtarı temizlendi." : `${providerLabel(provider)} kaydedildi ve seçildi.`;
  resultEl.className = "test-result ok";
  resultEl.classList.remove("hidden");
}

async function testProviderConnection(provider, inputEl, resultEl) {
  resultEl.textContent = "Bağlantı test ediliyor...";
  resultEl.className = "test-result";
  resultEl.classList.remove("hidden");
  const res = await fetch("/api/providers/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider, api_key: inputEl.value.trim() || undefined }),
  });
  const data = await res.json();
  if (data.ok) {
    resultEl.textContent = `Başarılı! Modeller: ${(data.models || []).slice(0, 4).join(", ") || "Hazır"}`;
    resultEl.className = "test-result ok";
    if (data.models && data.models.length && state.providersHealth[provider]) {
      state.providersHealth[provider].models = data.models;
      if (state.selectedProvider === provider) renderSelectedProviderState();
    }
  } else {
    resultEl.textContent = data.error || "Bağlantı doğrulanamadı.";
    resultEl.className = "test-result err";
  }
}

el.providerSelect.addEventListener("change", () => {
  state.selectedProvider = el.providerSelect.value;
  renderSelectedProviderState();
});
el.startBtn.addEventListener("click", () => runResearch(el.queryInput.value, false));
el.queryInput.addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") runResearch(el.queryInput.value, false);
});
el.followupBtn.addEventListener("click", () => runResearch(el.followupInput.value, true));
el.followupInput.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") runResearch(el.followupInput.value, true);
});
el.stopBtn.addEventListener("click", stopActiveRun);
el.newResearchBtn.addEventListener("click", resetWorkspace);
el.refreshHealthBtn.addEventListener("click", () => { fetchHealth(true); showToast("Durum yenilendi."); });
el.copyMdBtn.addEventListener("click", () => { if (state.currentMarkdown) copyText(state.currentMarkdown); });
el.downloadMdBtn.addEventListener("click", () => {
  if (state.currentReportId) {
    window.location.href = `/api/reports/${encodeURIComponent(state.currentReportId)}/download?format=md`;
  } else if (state.currentMarkdown) {
    const blob = new Blob([state.currentMarkdown], { type: "text/markdown;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "arastirma_raporu.md";
    a.click();
    URL.revokeObjectURL(a.href);
  }
});
el.downloadHtmlBtn.addEventListener("click", () => {
  if (state.currentReportId) window.location.href = `/api/reports/${encodeURIComponent(state.currentReportId)}/download?format=html`;
  else showToast("HTML indirmek için önce kaydedilmiş bir rapor açın.");
});
el.setupHelpBtn.addEventListener("click", () => openModal());
el.openSetupFromBanner.addEventListener("click", () => openModal(state.selectedProvider));
el.closeModalBtn.addEventListener("click", closeModal);
el.setupModal.addEventListener("click", (ev) => { if (ev.target === el.setupModal) closeModal(); });
document.querySelectorAll(".modal-tab").forEach((btn) => btn.addEventListener("click", () => switchModalTab(btn.dataset.tab)));
el.saveGeminiBtn.addEventListener("click", () => saveProviderKey("gemini", el.geminiKeyInput, el.geminiTestResult, false));
el.testGeminiBtn.addEventListener("click", () => testProviderConnection("gemini", el.geminiKeyInput, el.geminiTestResult));
el.clearGeminiBtn.addEventListener("click", () => saveProviderKey("gemini", el.geminiKeyInput, el.geminiTestResult, true));
el.saveGroqBtn.addEventListener("click", () => saveProviderKey("groq", el.groqKeyInput, el.groqTestResult, false));
el.testGroqBtn.addEventListener("click", () => testProviderConnection("groq", el.groqKeyInput, el.groqTestResult));
el.clearGroqBtn.addEventListener("click", () => saveProviderKey("groq", el.groqKeyInput, el.groqTestResult, true));
document.addEventListener("click", (ev) => {
  const btn = ev.target.closest(".copy-cmd-btn");
  if (btn && btn.dataset.copy) copyText(btn.dataset.copy);
});

(async function init() {
  await Promise.all([fetchModes(), fetchHealth(false), fetchReports()]);
})();
