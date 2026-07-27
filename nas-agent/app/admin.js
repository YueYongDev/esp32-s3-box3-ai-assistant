const $ = (id) => document.getElementById(id);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const actionHeaders = {"content-type": "application/json", "x-admin-action": "box3-dashboard"};
const state = {
  view: "overview", overview: null, sessions: [], sessionSource: "all",
  selectedSession: null, mcp: {settings: {}, mcpServers: {}}, skills: [],
  simSession: null, simTools: [], eventLevel: "", voiceCatalog: [], currentVoice: ""
};
const viewMeta = {
  overview: ["CONTROL PLANE / 01", "运行总览"],
  simulator: ["CONVERSATION LAB / 02", "对话模拟"],
  conversations: ["CONVERSATION MEMORY / 03", "会话记录"],
  mcp: ["CAPABILITY ROUTER / 04", "MCP 服务"],
  skills: ["BEHAVIOR LIBRARY / 05", "Skills"],
  models: ["MODEL ROUTING / 06", "模型与语音"],
  diagnostics: ["OBSERVABILITY / 07", "诊断日志"]
};

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmtTime = (value) => value ? new Date(value).toLocaleString("zh-CN", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}) : "—";
const shortId = (value) => value ? value.slice(0, 8) : "—";
const sourceName = (value) => value === "esp" ? "ESP" : value === "admin_simulator" ? "SIM" : "OTHER";
const endpointLabel = (config) => config.command ? `stdio · ${config.command}` : config.url ? `http · ${config.url}` : `socket · ${config.socket}`;

async function api(path, options = {}) {
  const response = await fetch(path, {cache: "no-store", ...options});
  if (response.status === 401) {
    location.replace("/admin/login");
    throw new Error("登录会话已失效");
  }
  const payload = await response.json().catch(() => ({detail: `HTTP ${response.status}`}));
  if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail));
  return payload;
}

function toast(message, error = false) {
  const item = document.createElement("div");
  item.className = `toast${error ? " error" : ""}`;
  item.textContent = message;
  $("toastStack").append(item);
  setTimeout(() => item.remove(), 3800);
}

function openView(name) {
  if (!viewMeta[name]) return;
  state.view = name;
  $$(".nav-item").forEach(item => item.classList.toggle("active", item.dataset.view === name));
  $$(".view").forEach(view => view.classList.toggle("active", view.id === `view-${name}`));
  [$("viewEyebrow").textContent, $("viewTitle").textContent] = viewMeta[name];
  history.replaceState(null, "", `#${name}`);
  refreshView(name).catch(error => toast(error.message, true));
}

async function refreshView(name = state.view) {
  if (name === "overview") await Promise.all([loadOverview(), loadSessions()]);
  if (name === "simulator" && state.simSession) await loadConversation(state.simSession, true);
  if (name === "conversations") await loadSessions(true);
  if (name === "mcp") await loadMcp();
  if (name === "skills") await loadSkills();
  if (name === "models") await Promise.all([loadModels(), loadVoices(), loadMijia()]);
  if (name === "diagnostics") await loadEvents();
}

async function loadOverview() {
  const x = await api("/api/admin/overview");
  state.overview = x;
  $("metricActive").textContent = x.active_sessions;
  $("metricSessions").textContent = x.total_sessions;
  $("metricTurns").textContent = x.total_utterances;
  $("metricErrors").textContent = x.total_errors;
  $("metricCatalog").textContent = x.agent_catalog.mcp_servers + x.agent_catalog.skills;
  $("overviewMcp").textContent = x.agent_catalog.mcp_servers;
  $("overviewSkills").textContent = x.agent_catalog.skills;
  $("runtimePill").textContent = `${x.pipeline.engine} · ${x.mock_mode ? "MOCK" : "LIVE"}`;
  $("runtimeState").textContent = "ONLINE";
  $("overviewNote").textContent = `运行 ${Math.floor(x.uptime_seconds / 3600)} 小时 · 会话保留 ${x.retention_days} 天 · ${x.store_transcripts ? "诊断正文开启" : "对话正文独立存储"}`;
  const labels = {asr:"ASR", llm:"PI", tts:"TTS"};
  $("providerStack").innerHTML = Object.entries(x.models).map(([key, item]) => `
    <div class="stack-row">
      <span class="stack-code">${labels[key]}</span>
      <div><b>${esc(item.model)}${item.voice ? ` / ${esc(item.voice)}` : ""}</b><small>${esc(item.endpoint)} · ${esc(item.provider || "OpenAI Compatible")}</small></div>
      <span class="tag ${x.mock_mode || item.credential ? "green" : "warn"}">${x.mock_mode ? "MOCK" : item.credential ? "READY" : "NO KEY"}</span>
    </div>`).join("");
}

async function loadSessions(renderMain = false) {
  const {items} = await api("/api/admin/sessions?limit=100");
  state.sessions = items;
  $("recentSessions").innerHTML = items.slice(0, 3).map(item => `
    <button class="session-chip" data-session="${esc(item.id)}">
      <b><span class="session-source">${sourceName(item.source)}</span> ${esc(item.display_name || shortId(item.id))}</b>
      <span>${esc(item.last_message || "还没有消息")}</span>
      <span>${fmtTime(item.last_message_at || item.connected_at)} · ${item.message_count} 条消息</span>
    </button>`).join("") || `<p class="empty">还没有会话。打开模拟器发出第一条消息。</p>`;
  if (renderMain || state.view === "conversations") renderSessionList();
}

function renderSessionList() {
  const items = state.sessions.filter(item => state.sessionSource === "all" || item.source === state.sessionSource);
  $("sessionList").innerHTML = items.map(item => `
    <button class="session-item ${state.selectedSession === item.id ? "active" : ""}" data-session="${esc(item.id)}">
      <span class="session-item-head"><b class="session-source">${sourceName(item.source)} · ${esc(item.display_name || shortId(item.id))}</b><time class="session-time">${fmtTime(item.last_message_at || item.connected_at)}</time></span>
      <p>${esc(item.last_message || "还没有消息")}</p>
    </button>`).join("") || `<p class="empty">没有匹配的会话。</p>`;
}

function renderMessages(messages, target, simulator = false) {
  const element = $(target);
  element.innerHTML = messages.map(message => `
    <div class="chat-bubble ${esc(message.role)}">
      <div class="who">${message.role === "user" ? (simulator ? "YOU / BROWSER" : "YOU") : "BOX-3 / PI"} · ${fmtTime(message.timestamp)}</div>
      <div class="body">${esc(message.content)}</div>
    </div>`).join("") || `<p class="empty">这条会话还没有消息。</p>`;
  element.scrollTop = element.scrollHeight;
}

async function loadConversation(sessionId, simulator = false) {
  const data = await api(`/api/admin/sessions/${encodeURIComponent(sessionId)}`);
  if (simulator) {
    state.simSession = sessionId;
    $("simSessionLabel").textContent = `${shortId(sessionId)} · ${data.messages.length} 条消息`;
    renderMessages(data.messages, "simMessages", true);
    return;
  }
  state.selectedSession = sessionId;
  renderSessionList();
  $("conversationHead").innerHTML = `<div><h3>${esc(data.item.display_name || shortId(sessionId))}</h3><small class="conversation-meta">${sourceName(data.item.source)} · ${esc(data.item.status)} · ${data.messages.length} 条消息 · ${fmtTime(data.item.connected_at)}</small></div>`;
  renderMessages(data.messages, "conversationMessages");
}

async function sendSimulator(event) {
  event.preventDefault();
  const message = $("simInput").value.trim();
  if (!message) return;
  const button = $("simSend");
  button.disabled = true;
  $("simInput").value = "";
  if ($("simMessages").querySelector(".chat-empty")) $("simMessages").innerHTML = "";
  $("simMessages").insertAdjacentHTML("beforeend", `<div class="chat-bubble user"><div class="who">YOU / BROWSER · NOW</div><div class="body">${esc(message)}</div></div><div class="chat-bubble assistant pending" id="pendingAnswer"><div class="who">BOX-3 / PI · THINKING</div><div class="body">正在调用 Pi Agent…</div></div>`);
  $("simMessages").scrollTop = $("simMessages").scrollHeight;
  try {
    const result = await api("/api/admin/simulator/messages", {
      method: "POST", headers: actionHeaders,
      body: JSON.stringify({message, session_id: state.simSession})
    });
    state.simSession = result.session_id;
    state.simTools = result.tools || [];
    renderToolTrace();
    await Promise.all([loadConversation(result.session_id, true), loadSessions()]);
  } catch (error) {
    $("pendingAnswer")?.remove();
    toast(error.message, true);
  } finally {
    button.disabled = false;
    $("simInput").focus();
  }
}

function renderToolTrace() {
  const completed = state.simTools.filter(item => item.phase === "end");
  $("toolCount").textContent = `${completed.length} CALLS`;
  $("simTools").innerHTML = state.simTools.map(item => `
    <div class="trace ${item.event?.isError ? "error" : ""}">
      <b>${esc(item.name)}</b><small>${esc(item.phase.toUpperCase())}${item.event?.isError ? " · ERROR" : ""}</small>
    </div>`).join("") || `<p class="empty">这一轮没有调用工具。</p>`;
}

async function newSimulator() {
  if (state.simSession) {
    try { await api(`/api/admin/simulator/sessions/${encodeURIComponent(state.simSession)}`, {method:"DELETE", headers:{"x-admin-action":"box3-dashboard"}}); }
    catch (_) { /* A stale simulator session should not prevent a new one. */ }
  }
  state.simSession = null; state.simTools = [];
  $("simSessionLabel").textContent = "尚未创建会话";
  $("simMessages").innerHTML = `<div class="chat-empty"><b>新的模拟设备已就绪</b><span>发送消息后创建 Pi 会话</span></div>`;
  renderToolTrace();
}

async function loadMcp() {
  state.mcp = await api("/api/admin/mcp");
  renderMcp();
}

function renderMcp() {
  const query = $("mcpSearch").value.trim().toLowerCase();
  const entries = Object.entries(state.mcp.mcpServers).filter(([name]) => name.includes(query));
  $("mcpGrid").innerHTML = entries.map(([name, config]) => {
    const enabled = !config.disabled;
    const toolMode = config.directTools === true ? "ALL DIRECT" : Array.isArray(config.directTools) ? `${config.directTools.length} DIRECT` : "PROXY";
    return `<article class="resource-card ${enabled ? "" : "off"}">
      <div class="resource-top"><span class="resource-icon">MCP</span><button class="toggle ${enabled ? "on" : ""}" data-mcp-toggle="${esc(name)}" aria-label="${enabled ? "停用" : "启用"} ${esc(name)}"></button></div>
      <h3>${esc(name)}</h3><p>${esc(endpointLabel(config))}</p>
      <div class="resource-meta">${esc(config.lifecycle || "lazy")} · ${toolMode}</div>
      <div class="resource-actions"><button data-mcp-edit="${esc(name)}">编辑配置</button><button class="danger" data-mcp-delete="${esc(name)}">删除</button></div>
    </article>`;
  }).join("") || `<p class="empty">没有 MCP 服务。点击“添加 MCP”直接接入第三方服务。</p>`;
}

function linesToObject(text) {
  return Object.fromEntries(text.split("\n").map(line => line.trim()).filter(Boolean).map(line => {
    const index = line.indexOf("="); return index < 0 ? [line, ""] : [line.slice(0,index).trim(), line.slice(index+1).trim()];
  }));
}
function objectToLines(value) { return Object.entries(value || {}).map(([key,item]) => `${key}=${item}`).join("\n"); }

function openMcp(name = "") {
  const config = name ? state.mcp.mcpServers[name] : {};
  const transport = config.command ? "command" : config.url ? "url" : config.socket ? "socket" : "command";
  $("mcpDialogTitle").textContent = name ? `编辑 ${name}` : "添加 MCP";
  $("mcpName").value = name; $("mcpName").disabled = Boolean(name);
  $("mcpTransport").value = transport; $("mcpTarget").value = config[transport] || "";
  $("mcpArgs").value = (config.args || []).join("\n");
  $("mcpLifecycle").value = config.lifecycle || "lazy";
  $("mcpDirectTools").value = config.directTools === true ? "*" : Array.isArray(config.directTools) ? config.directTools.join(", ") : "";
  $("mcpSecrets").value = objectToLines(config.env || config.headers || {});
  $("mcpEnabled").checked = !config.disabled; $("mcpFormStatus").textContent = "";
  updateMcpTransport();
  $("mcpDialog").showModal();
}

function updateMcpTransport() {
  const type = $("mcpTransport").value;
  $("mcpTargetLabel").firstChild.textContent = type === "command" ? "Command" : type === "url" ? "HTTP / SSE URL" : "Socket path";
  $("mcpTarget").placeholder = type === "command" ? "npx" : type === "url" ? "https://example.com/mcp" : "/run/service.sock";
  $("mcpArgsLabel").style.display = type === "command" ? "grid" : "none";
}

async function saveMcp(event) {
  event.preventDefault();
  const name = $("mcpName").value.trim();
  const transport = $("mcpTransport").value;
  const config = {
    [transport]: $("mcpTarget").value.trim(),
    lifecycle: $("mcpLifecycle").value,
    disabled: !$("mcpEnabled").checked
  };
  if (transport === "command") {
    config.args = $("mcpArgs").value.split("\n").map(v => v.trim()).filter(Boolean);
    config.env = linesToObject($("mcpSecrets").value);
  } else {
    config.headers = linesToObject($("mcpSecrets").value);
  }
  const direct = $("mcpDirectTools").value.trim();
  if (direct === "*") config.directTools = true;
  else if (direct) config.directTools = direct.split(",").map(v => v.trim()).filter(Boolean);
  try {
    await api(`/api/admin/mcp/${encodeURIComponent(name)}`, {method:"PUT", headers:actionHeaders, body:JSON.stringify({config})});
    $("mcpDialog").close(); toast(`MCP ${name} 已保存，Pi 会话已重载`); await Promise.all([loadMcp(), loadOverview()]);
  } catch (error) { $("mcpFormStatus").textContent = error.message; }
}

async function toggleMcp(name) {
  const enabled = Boolean(state.mcp.mcpServers[name]?.disabled);
  await api(`/api/admin/mcp/${encodeURIComponent(name)}/enabled`, {method:"POST", headers:actionHeaders, body:JSON.stringify({enabled})});
  toast(`${name} 已${enabled ? "启用" : "停用"}`); await loadMcp();
}
async function deleteMcp(name) {
  if (!confirm(`确定删除 MCP 服务“${name}”？此操作不会删除第三方服务本身。`)) return;
  await api(`/api/admin/mcp/${encodeURIComponent(name)}`, {method:"DELETE", headers:{"x-admin-action":"box3-dashboard"}});
  toast(`${name} 已删除`); await Promise.all([loadMcp(), loadOverview()]);
}

async function loadSkills() {
  const {items} = await api("/api/admin/skills");
  state.skills = items; renderSkills();
}
function renderSkills() {
  const query = $("skillSearch").value.trim().toLowerCase();
  const items = state.skills.filter(item => `${item.name} ${item.description}`.toLowerCase().includes(query));
  $("skillGrid").innerHTML = items.map(item => `<article class="resource-card ${item.enabled ? "" : "off"}">
    <div class="resource-top"><span class="resource-icon">SKL</span><button class="toggle ${item.enabled ? "on" : ""}" data-skill-toggle="${esc(item.name)}" aria-label="${item.enabled ? "停用" : "启用"} ${esc(item.name)}"></button></div>
    <h3>${esc(item.name)}</h3><p>${esc(item.description || "未填写触发说明")}</p>
    <div class="resource-meta">${item.source === "managed" ? "MANAGED / 可编辑" : "BUNDLED / 内置"} · ${item.enabled ? "ENABLED" : "DISABLED"}</div>
    <div class="resource-actions">${item.editable ? `<button data-skill-edit="${esc(item.name)}">编辑正文</button><button class="danger" data-skill-delete="${esc(item.name)}">删除</button>` : `<button data-skill-view="${esc(item.name)}">查看正文</button>`}</div>
  </article>`).join("") || `<p class="empty">没有匹配的 Skill。</p>`;
}

function openSkill(name = "", readOnly = false) {
  const item = name ? state.skills.find(skill => skill.name === name) : null;
  $("skillDialogTitle").textContent = item ? `${readOnly ? "查看" : "编辑"} ${item.name}` : "新建 Skill";
  $("skillName").value = item?.name || ""; $("skillName").disabled = Boolean(item);
  $("skillDescription").value = item?.description || ""; $("skillBody").value = item?.body || "";
  [$("skillDescription"), $("skillBody")].forEach(field => field.disabled = readOnly);
  $("skillForm").querySelector('button[type="submit"]').style.display = readOnly ? "none" : "block";
  $("skillFormStatus").textContent = ""; $("skillDialog").showModal();
}
async function saveSkill(event) {
  event.preventDefault();
  const name = $("skillName").value.trim();
  try {
    await api(`/api/admin/skills/${encodeURIComponent(name)}`, {method:"PUT", headers:actionHeaders, body:JSON.stringify({description:$("skillDescription").value, body:$("skillBody").value})});
    $("skillDialog").close(); toast(`Skill ${name} 已保存，Pi 会话已重载`); await Promise.all([loadSkills(), loadOverview()]);
  } catch (error) { $("skillFormStatus").textContent = error.message; }
}
async function toggleSkill(name) {
  const item = state.skills.find(skill => skill.name === name);
  await api(`/api/admin/skills/${encodeURIComponent(name)}/enabled`, {method:"POST", headers:actionHeaders, body:JSON.stringify({enabled:!item.enabled})});
  toast(`${name} 已${item.enabled ? "停用" : "启用"}`); await loadSkills();
}
async function deleteSkill(name) {
  if (!confirm(`确定删除后台 Skill“${name}”？`)) return;
  await api(`/api/admin/skills/${encodeURIComponent(name)}`, {method:"DELETE", headers:{"x-admin-action":"box3-dashboard"}});
  toast(`${name} 已删除`); await Promise.all([loadSkills(), loadOverview()]);
}

function setKeyTag(id, configured) {
  $(id).textContent = configured ? "READY" : "NO KEY";
  $(id).className = `tag ${configured ? "green" : "warn"}`;
}
async function loadModels() {
  const x = await api("/api/admin/models/config");
  $("asrProvider").value=x.asr.provider; $("asrBaseUrl").value=x.asr.base_url; $("asrModel").value=x.asr.model;
  $("asrLanguage").value=x.asr.language; $("asrEnableItn").checked=x.asr.enable_itn;
  $("llmBaseUrl").value=x.llm.base_url; $("llmModel").value=x.llm.model;
  $("ttsProvider").value=x.tts.provider; $("ttsBaseUrl").value=x.tts.base_url; $("ttsModel").value=x.tts.model;
  $("ttsLanguageType").value=x.tts.language_type; $("ttsResponseFormat").value=x.tts.response_format;
  ["asrApiKey","llmApiKey","ttsApiKey"].forEach(id => $(id).value = "");
  setKeyTag("asrKeyTag",x.asr.api_key_configured); setKeyTag("llmKeyTag",x.llm.api_key_configured); setKeyTag("ttsKeyTag",x.tts.api_key_configured);
}
async function saveModels(event) {
  event.preventDefault(); $("saveModelsButton").disabled = true; $("modelStatus").textContent = "正在保存并回收 Pi 会话…";
  const payload = {
    asr_provider:$("asrProvider").value, asr_base_url:$("asrBaseUrl").value, asr_api_key:$("asrApiKey").value,
    asr_model:$("asrModel").value, asr_language:$("asrLanguage").value, asr_enable_itn:$("asrEnableItn").checked,
    llm_base_url:$("llmBaseUrl").value, llm_api_key:$("llmApiKey").value, llm_model:$("llmModel").value,
    tts_provider:$("ttsProvider").value, tts_base_url:$("ttsBaseUrl").value, tts_api_key:$("ttsApiKey").value,
    tts_model:$("ttsModel").value, tts_language_type:$("ttsLanguageType").value, tts_response_format:$("ttsResponseFormat").value
  };
  try {
    await api("/api/admin/models/config", {method:"POST",headers:actionHeaders,body:JSON.stringify(payload)});
    $("modelStatus").textContent = "已保存；下一条 Pi 会话使用新模型。"; toast("模型配置已生效"); await Promise.all([loadModels(), loadOverview()]);
  } catch (error) { $("modelStatus").textContent = error.message; toast(error.message,true); }
  finally { $("saveModelsButton").disabled = false; }
}

async function loadVoices() {
  const data = await api("/api/admin/tts/voices"); state.voiceCatalog = data.items; state.currentVoice = data.current;
  $("voiceSelect").innerHTML = data.items.map(item => `<option value="${esc(item.id)}">${esc(item.name)} · ${esc(item.id)} · ${esc(item.locale)}</option>`).join("");
  $("voiceSelect").value = data.current; renderVoice();
}
function renderVoice() {
  const voice = state.voiceCatalog.find(item => item.id === $("voiceSelect").value);
  $("voiceCurrent").textContent = state.currentVoice || "—";
  $("voiceDescription").textContent = voice ? `${voice.name} · ${voice.gender} · ${voice.locale} — ${voice.description}` : "未找到音色说明";
}
async function saveVoice() {
  const voice = $("voiceSelect").value;
  const result = await api("/api/admin/tts/voice", {method:"POST",headers:actionHeaders,body:JSON.stringify({voice})});
  state.currentVoice = result.voice.id; renderVoice(); toast(`音色已切换为 ${result.voice.name}`);
}

let mijiaTimer;
function renderMijia(x) {
  const map = {authenticated:"已登录", pending:"等待扫码", not_authenticated:"未登录", error:"异常"};
  $("mijiaTag").textContent = map[x.status] || x.status; $("mijiaTag").className = `tag ${x.status === "authenticated" ? "green" : x.status === "error" ? "error" : "warn"}`;
  $("mijiaMessage").textContent = x.message; $("mijiaLoginButton").disabled = x.status === "pending";
  $("mijiaLoginButton").textContent = x.status === "authenticated" ? "检查 / 刷新登录" : x.status === "pending" ? "等待扫码…" : "开始扫码登录";
  if (x.qr_data_url) { $("mijiaQr").src=x.qr_data_url; $("mijiaQrWrap").classList.add("visible"); }
  else { $("mijiaQrWrap").classList.remove("visible"); $("mijiaQr").removeAttribute("src"); }
  clearTimeout(mijiaTimer); if (x.status === "pending") mijiaTimer=setTimeout(loadMijia,2000);
}
async function loadMijia() { renderMijia(await api("/api/admin/mijia/status")); }
async function startMijiaLogin() { renderMijia(await api("/api/admin/mijia/login", {method:"POST",headers:{"x-admin-action":"box3-dashboard"}})); }

async function loadEvents() {
  const query = state.eventLevel ? `?limit=200&level=${state.eventLevel}` : "?limit=200";
  const {items} = await api(`/api/admin/events${query}`);
  $("eventList").innerHTML = items.map(item => `<div class="event">
    <time>${fmtTime(item.timestamp)}</time><span class="level ${esc(item.level)}">${esc(item.level.toUpperCase())}</span>
    <span class="event-category">${esc(item.category)}${item.session_id ? ` / ${shortId(item.session_id)}` : ""}</span>
    <span class="event-message">${esc(item.message)}</span>
    ${Object.keys(item.details || {}).length ? `<span class="event-detail">${esc(JSON.stringify(item.details))}</span>` : ""}
  </div>`).join("") || `<p class="empty">没有匹配的诊断事件。</p>`;
}

function bindEvents() {
  $$(".nav-item").forEach(item => item.addEventListener("click", () => openView(item.dataset.view)));
  $$("[data-jump]").forEach(item => item.addEventListener("click", () => openView(item.dataset.jump)));
  $("refreshButton").addEventListener("click", () => refreshView().catch(error => toast(error.message,true)));
  $("logoutButton").addEventListener("click", async () => { await fetch("/api/admin/logout",{method:"POST"}); location.replace("/admin/login"); });
  $("simForm").addEventListener("submit", sendSimulator); $("newSimButton").addEventListener("click", newSimulator);
  $("simInput").addEventListener("keydown", event => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("simForm").requestSubmit(); } });
  $("addMcpButton").addEventListener("click", () => openMcp()); $("mcpSearch").addEventListener("input", renderMcp);
  $("mcpTransport").addEventListener("change", updateMcpTransport); $("mcpForm").addEventListener("submit", saveMcp);
  $("addSkillButton").addEventListener("click", () => openSkill()); $("skillSearch").addEventListener("input", renderSkills); $("skillForm").addEventListener("submit", saveSkill);
  $("modelForm").addEventListener("submit", saveModels); $("voiceSelect").addEventListener("change", renderVoice); $("saveVoiceButton").addEventListener("click", saveVoice); $("mijiaLoginButton").addEventListener("click", startMijiaLogin);
  $$(".dialog-close,.dialog-cancel").forEach(button => button.addEventListener("click", () => button.closest("dialog").close()));
  document.addEventListener("click", event => {
    const session = event.target.closest("[data-session]"); if (session) { openView("conversations"); loadConversation(session.dataset.session).catch(error=>toast(error.message,true)); }
    const mcpToggle=event.target.closest("[data-mcp-toggle]"); if(mcpToggle) toggleMcp(mcpToggle.dataset.mcpToggle).catch(error=>toast(error.message,true));
    const mcpEdit=event.target.closest("[data-mcp-edit]"); if(mcpEdit) openMcp(mcpEdit.dataset.mcpEdit);
    const mcpDelete=event.target.closest("[data-mcp-delete]"); if(mcpDelete) deleteMcp(mcpDelete.dataset.mcpDelete).catch(error=>toast(error.message,true));
    const skillToggle=event.target.closest("[data-skill-toggle]"); if(skillToggle) toggleSkill(skillToggle.dataset.skillToggle).catch(error=>toast(error.message,true));
    const skillEdit=event.target.closest("[data-skill-edit]"); if(skillEdit) openSkill(skillEdit.dataset.skillEdit);
    const skillView=event.target.closest("[data-skill-view]"); if(skillView) openSkill(skillView.dataset.skillView,true);
    const skillDelete=event.target.closest("[data-skill-delete]"); if(skillDelete) deleteSkill(skillDelete.dataset.skillDelete).catch(error=>toast(error.message,true));
  });
  $$("[data-source]").forEach(button => button.addEventListener("click", () => { $$("[data-source]").forEach(x=>x.classList.remove("active")); button.classList.add("active"); state.sessionSource=button.dataset.source; renderSessionList(); }));
  $$("[data-level]").forEach(button => button.addEventListener("click", () => { $$("[data-level]").forEach(x=>x.classList.remove("active")); button.classList.add("active"); state.eventLevel=button.dataset.level; loadEvents().catch(error=>toast(error.message,true)); }));
}

bindEvents();
openView(location.hash.slice(1) || "overview");
setInterval(() => {
  if (["overview","conversations"].includes(state.view)) refreshView(state.view).catch(() => {});
}, 12000);
