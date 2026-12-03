"use strict";

const byId = (id) => document.getElementById(id);
const message = byId("message");
const send = byId("send");
const compose = byId("compose");
const retryConnection = byId("reload");
const historyPanel = byId("history-panel");
const historyToggle = byId("history-toggle");
const historyTitle = byId("history-title");
const historyList = byId("history-list");
const historyStatus = byId("history-status");
const historyMore = byId("history-more");
const scrim = byId("scrim");
const pageRegions = [byId("topbar"), byId("dossier"), byId("chat")];
const dockedHistory = window.matchMedia("(min-width: 1360px)");
const finePointer = window.matchMedia("(pointer: fine)");
const historyDate = new Intl.DateTimeFormat("zh-CN", {dateStyle: "medium", timeStyle: "short"});
const REPLY_SPEAKER = "乌尔饼干";
const LINK_TEXT = {connecting: "连接中", online: "已连接", lost: "未连接"};
const PROPOSAL_STATUS = {proposed: "待审"};
const RECONNECT_NOTICE = "服务已重新启动。请重新连接，核对当前工作区后再继续。";
const RECONNECTED_NOTICE = "已重新读取工作区，请核对当前人格与工作区后继续。";
let pending = null;
let connected = false;
let busy = false;
let currentMode = "";
let instanceId = "";
let workspaceGeneration = 0;
let publishedId = null;
let historyOpen = false;
let historyVersion = 0;
let historyBefore = null;
let historySeen = new Set();

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined && text !== null) element.textContent = String(text);
  return element;
}

const shortId = (id) => (id.length > 12 ? id.slice(0, 8) : id);
const version = (value) => (value === undefined || value === null ? null : "v" + value);
const sourceTurn = (value) => (value ? "来源轮次 " + value : null);

function status(text, error = false) {
  const line = byId("status");
  line.textContent = text;
  line.classList.toggle("error", error);
}

function setLink(state) {
  byId("link").dataset.link = state;
  byId("link-text").textContent = LINK_TEXT[state];
}

function controls() {
  message.disabled = !connected;
  message.readOnly = busy || Boolean(pending);
  send.disabled = !connected || busy || !message.value.trim();
  send.textContent = busy ? "处理中…" : pending ? "重试本轮" : "发送";
  compose.dataset.state = busy ? "busy" : pending ? "pending" : connected ? "idle" : "offline";
  const flag = byId("stage-flag");
  flag.textContent = busy ? "新一轮处理中" : pending ? "新一轮待重试" : "";
  flag.dataset.tone = busy ? "busy" : "pending";
  flag.hidden = !flag.textContent;
}

function showTurn(turn, fresh = false) {
  byId("proposals").open = false;
  byId("proposal-list").replaceChildren();
  publishedId = turn?.request_id || null;
  byId("basis").open = false;
  byId("basis-body").replaceChildren();
  byId("basis-body").removeAttribute("aria-busy");
  byId("empty").hidden = Boolean(turn);
  const box = byId("turn");
  box.hidden = !turn;
  byId("user-message").textContent = turn?.message || "";
  byId("reply").textContent = turn?.reply || "";
  const source = byId("reply-mode");
  source.hidden = !turn?.model_mode || turn.model_mode === currentMode;
  source.textContent = source.hidden ? "" : "本轮来自" + turn.model_mode;
  const code = byId("turn-code");
  code.hidden = !publishedId;
  code.title = publishedId || "";
  byId("turn-id").textContent = publishedId ? "#" + shortId(publishedId) : "";
  box.classList.remove("fresh");
  if (fresh && turn) {
    void box.offsetWidth;
    box.classList.add("fresh");
  }
}

/* ---------- 历史对话 ---------- */

function historyRow(turn) {
  const row = node("li", "log-entry");
  row.tabIndex = -1;
  const metadata = node("div", "history-metadata");
  if (turn.committed_at) {
    const date = new Date(turn.committed_at);
    const time = node("time");
    if (Number.isFinite(date.getTime())) {
      time.dateTime = turn.committed_at;
      time.textContent = historyDate.format(date);
    } else {
      time.textContent = turn.committed_at;
    }
    metadata.append(time);
  }
  if (turn.model_mode) metadata.append(node("span", "chip", turn.model_mode));
  if (turn.request_id) {
    const code = node("span", "log-id", "#" + shortId(turn.request_id));
    code.title = turn.request_id;
    metadata.append(code);
  }
  row.append(metadata);
  for (const [role, content, kind] of [["你", turn.message, "user"], [REPLY_SPEAKER, turn.reply, "persona"]]) {
    row.append(node("h3", "speaker speaker-" + kind, role), node("p", "log-text", content));
  }
  return row;
}

async function loadHistory() {
  const generation = historyVersion;
  const earlier = historyBefore !== null;
  const path = earlier ? "/api/history?before=" + historyBefore : "/api/history";
  historyMore.disabled = true;
  historyStatus.classList.remove("error");
  historyStatus.textContent = earlier ? "正在读取更早对话…" : "正在读取历史对话…";
  try {
    const page = await request(path);
    if (generation !== historyVersion || !historyOpen) return;
    // 刷新或连续加载时，同一轮只出现一次。
    const rows = [];
    for (const turn of page.turns) {
      if (historySeen.has(turn.request_id)) continue;
      historySeen.add(turn.request_id);
      rows.push(historyRow(turn));
    }
    historyList.append(...rows);
    historyBefore = page.next_before;
    historyMore.hidden = historyBefore === null;
    historyMore.textContent = "加载更早对话";
    historyMore.dataset.action = "";
    if (!historyList.childElementCount) {
      historyStatus.textContent = "这个工作区还没有历史对话。";
    } else if (earlier) {
      historyStatus.textContent = (rows.length ? "已加载 " + rows.length + " 轮更早对话。" : "")
        + (historyBefore === null ? "已到最早一轮。" : "");
      // 新内容接在原位置之后，焦点随之落到第一条新记录，阅读位置不变。
      const target = rows[0] || (historyMore.hidden ? historyTitle : null);
      target?.focus({preventScroll: true});
    } else {
      historyStatus.textContent = "";
    }
  } catch (error) {
    if (generation !== historyVersion || !historyOpen) return;
    historyStatus.textContent = error.message;
    historyStatus.classList.add("error");
    historyMore.textContent = "重新读取历史对话";
    historyMore.hidden = false;
  } finally {
    if (generation === historyVersion) historyMore.disabled = false;
  }
}

function resetHistory() {
  historyVersion += 1;
  historyBefore = null;
  historySeen = new Set();
  historyList.replaceChildren();
  const reconnect = !connected && !retryConnection.hidden;
  historyStatus.classList.toggle("error", reconnect);
  historyStatus.textContent = connected ? "" : byId("status").textContent;
  historyMore.hidden = !reconnect;
  historyMore.disabled = false;
  historyMore.dataset.action = reconnect ? "reconnect" : "";
  if (reconnect) historyMore.textContent = "重新连接";
  if (connected && historyOpen) loadHistory();
}

// 宽屏时面板停靠在右侧；较窄时覆盖聊天区，其余区域暂不可操作。
function applyHistoryMode() {
  const overlay = historyOpen && !dockedHistory.matches;
  for (const region of pageRegions) region.inert = overlay;
  scrim.hidden = !overlay;
  document.documentElement.classList.toggle("overlay-lock", overlay);
}

function setHistoryOpen(open) {
  if (open === historyOpen) return;
  historyOpen = open;
  historyPanel.hidden = !open;
  historyToggle.setAttribute("aria-expanded", String(open));
  document.body.classList.toggle("history-open", open);
  applyHistoryMode();
  resetHistory();
  if (open) historyTitle.focus();
  else historyToggle.focus();
}

historyToggle.addEventListener("click", () => setHistoryOpen(!historyOpen));
byId("history-close").addEventListener("click", () => setHistoryOpen(false));
scrim.addEventListener("click", () => setHistoryOpen(false));
historyPanel.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  event.preventDefault();
  setHistoryOpen(false);
});
historyMore.addEventListener("click", async () => {
  if (historyMore.dataset.action !== "reconnect") {
    loadHistory();
    return;
  }
  await connect(RECONNECTED_NOTICE);
  if (historyOpen) (connected ? historyTitle : historyMore).focus();
});
dockedHistory.addEventListener("change", () => {
  applyHistoryMode();
  if (historyOpen && !dockedHistory.matches && !historyPanel.contains(document.activeElement)) {
    historyTitle.focus();
  }
});

/* ---------- 本轮记忆依据 ---------- */

function record(text, meta = [], textClass = "") {
  const item = node("li", "record");
  if (text) item.append(node("p", ("record-text " + textClass).trim(), text));
  const line = meta.filter(Boolean).join(" · ");
  if (line) item.append(node("p", "record-meta", line));
  return item;
}

function group(title, items) {
  const section = node("section", "basis-group");
  const list = node("ul", "record-list");
  list.append(...items);
  section.append(node("h4", "group-title", title), list);
  return section;
}

function renderBasis(basis) {
  const parts = [];
  if (basis.reference?.reason) parts.push(node("p", "basis-lead", basis.reference.reason));
  const groups = [];
  const choices = basis.choices ?? [];
  if (choices.length) groups.push(group("待确认", choices.map((choice) => record(choice.title))));
  const events = basis.events ?? [];
  if (events.length) {
    groups.push(group("选用事件", events.map((event) => {
      const item = record(event.title, ["事件 " + event.record_id, version(event.version), sourceTurn(event.source_turn)]);
      const notes = event.notes ?? [];
      if (notes.length) {
        const list = node("ul", "record-notes");
        for (const note of notes) {
          list.append(node("li", "", ["笔记 " + note.record_id, version(note.version), note.field, sourceTurn(note.source_turn)]
            .filter(Boolean).join(" · ")));
        }
        item.append(list);
      }
      return item;
    })));
  }
  const rules = basis.rules ?? [];
  if (rules.length) {
    groups.push(group("行为规则", rules.map((rule) =>
      record(rule.reason, ["规则 " + rule.record_id, version(rule.version), sourceTurn(rule.source_turn)]))));
  }
  const written = [
    ...(basis.written_rules ?? []).map((rule) => record("形成规则", ["规则 " + rule.record_id, version(rule.version)])),
    ...(basis.written_events ?? []).map((id) => record("记录事件", ["事件 " + id]))
  ];
  if (written.length) groups.push(group("本轮写入", written));
  if (!groups.length) parts.push(node("p", "muted", "本轮没有选用历史事件或行为规则。"));
  return [...parts, ...groups];
}

byId("basis").addEventListener("toggle", async () => {
  const id = publishedId;
  if (!connected || !byId("basis").open || !id) return;
  const generation = workspaceGeneration;
  const current = () => generation === workspaceGeneration && id === publishedId && byId("basis").open;
  const output = byId("basis-body");
  output.replaceChildren(node("p", "muted", "正在读取依据…"));
  output.setAttribute("aria-busy", "true");
  try {
    const basis = await request("/api/basis?turn=" + encodeURIComponent(id));
    if (!current()) return;
    output.replaceChildren(...renderBasis(basis));
  } catch (error) {
    if (current()) output.replaceChildren(node("p", "error-text", error.message));
  } finally {
    if (current()) output.removeAttribute("aria-busy");
  }
});

/* ---------- 人格修订提案 ---------- */

function compareSide(className, label, text) {
  const side = node("div", "compare-side " + className);
  side.append(node("p", "compare-label", label), node("p", "compare-text", text || "（空）"));
  return side;
}

function comparison(title, before, after) {
  const section = node("section", "compare");
  const grid = node("div", "compare-grid");
  const arrow = node("span", "compare-arrow");
  arrow.setAttribute("aria-hidden", "true");
  grid.append(compareSide("compare-old", ...before), arrow, compareSide("compare-new", ...after));
  section.append(node("h4", "group-title", title), grid);
  return section;
}

function evidence(title, tone, rows) {
  const items = rows.map((row) => record(row.quote,
    [sourceTurn(row.source_turn), row.record_id && "规则 " + row.record_id, version(row.version)], "evidence-quote"));
  if (!items.length) items.push(record("暂无", [], "muted"));
  const section = group(title + " · " + rows.length, items);
  section.classList.add("evidence-" + tone);
  return section;
}

function renderProposal(proposal) {
  const card = node("article", "proposal");
  const head = node("header", "proposal-head");
  head.append(node("h3", "proposal-title", "修订提案 " + (version(proposal.version) || "")),
    node("span", "badge", PROPOSAL_STATUS[proposal.status] || proposal.status || "待审"));
  const origin = [proposal.record_id && "记录 " + proposal.record_id, sourceTurn(proposal.source_turn)].filter(Boolean);
  if (origin.length) head.append(node("p", "record-meta proposal-origin", origin.join(" · ")));
  const proofs = node("div", "evidence");
  proofs.append(evidence("支持证据", "support", proposal.support ?? []), evidence("限制证据", "limit", proposal.limits ?? []));
  card.append(head,
    comparison("人格条款", ["原条款", proposal.old_clause], ["拟议条款", proposal.new_clause]),
    comparison("规则变化", ["原行为规则", proposal.old_action], ["拟议行为规则", proposal.new_action]),
    proofs);
  return card;
}

byId("proposals").addEventListener("toggle", async () => {
  if (!connected || !byId("proposals").open) return;
  const id = publishedId;
  const generation = workspaceGeneration;
  const current = () => generation === workspaceGeneration && id === publishedId && byId("proposals").open;
  const list = byId("proposal-list");
  list.replaceChildren(node("p", "muted", "正在读取提案…"));
  try {
    const {proposals} = await request("/api/proposals");
    if (!current()) return;
    list.replaceChildren(...(proposals.length ? proposals.map(renderProposal) : [node("p", "muted", "当前没有待审提案。")]));
  } catch (error) {
    if (current()) list.replaceChildren(node("p", "error-text", error.message));
  }
});

/* ---------- 连接与发送 ---------- */

function invalidateWorkspace() {
  workspaceGeneration += 1;
  connected = false;
  busy = false;
  pending = null;
  instanceId = "";
  currentMode = "";
  message.value = "";
  showTurn(null);
  byId("empty").hidden = true;
  for (const id of ["persona-name", "workspace", "destination-workspace", "history-workspace", "mode"]) {
    byId(id).textContent = "…";
  }
  document.title = "乌尔饼干 Ulpiscuit · 记忆工作区";
  setLink("lost");
  status(RECONNECT_NOTICE, true);
  retryConnection.hidden = false;
  controls();
  resetHistory();
}

async function request(path, options) {
  const generation = workspaceGeneration;
  let response;
  try {
    if (instanceId && path !== "/api/state") {
      options = {...options, headers: {...options?.headers, "X-MOSS-Instance": instanceId}};
    }
    response = await fetch(path, options);
  } catch {
    if (generation === workspaceGeneration) setLink("lost");
    throw new Error("连接已中断。请确认本地服务正在运行，再重试。");
  }
  const responseInstance = response.headers.get("X-MOSS-Instance");
  if (generation === workspaceGeneration && path !== "/api/state" && response.status === 409
      && responseInstance && responseInstance !== instanceId) {
    invalidateWorkspace();
    if (path === "/api/turn") connect(RECONNECTED_NOTICE);
    throw new Error(RECONNECT_NOTICE);
  }
  if (generation === workspaceGeneration && connected) setLink("online");
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("未收到完整响应，请重试。");
  }
  if (!response.ok) {
    const error = new Error(data?.error || "请求失败，请重试。");
    error.status = response.status;
    throw error;
  }
  if (path === "/api/state" && generation === workspaceGeneration) {
    if (!responseInstance) throw new Error("工作区响应缺少实例标识，请重新连接。");
    instanceId = responseInstance;
  }
  return data;
}

async function connect(notice = "") {
  const generation = ++workspaceGeneration;
  connected = false;
  busy = false;
  retryConnection.hidden = true;
  setLink("connecting");
  status("正在读取工作区…");
  resetHistory();
  controls();
  try {
    const state = await request("/api/state");
    if (generation !== workspaceGeneration) return;
    const persona = state.persona_name || state.workspace;
    byId("workspace").textContent = state.workspace;
    byId("destination-workspace").textContent = state.workspace;
    byId("history-workspace").textContent = state.workspace;
    byId("persona-name").textContent = persona;
    document.title = persona + " · 乌尔饼干 Ulpiscuit";
    currentMode = state.mode;
    byId("mode").textContent = currentMode;
    showTurn(state.latest);
    pending = state.pending ? {request_id: state.pending.request_id, message: state.pending.message} : null;
    message.value = pending?.message || "";
    connected = true;
    setLink("online");
    resetHistory();
    const pendingMode = state.pending?.model_mode;
    const changedMode = pendingMode && pendingMode !== currentMode;
    const pendingNotice = changedMode ? "待处理轮次来自" + pendingMode + "，请使用原模型配置重试。"
      : pending ? "本轮尚未完成，可以重试。" : "";
    status([notice, pendingNotice].filter(Boolean).join(" "), Boolean(changedMode));
  } catch (error) {
    if (generation !== workspaceGeneration) return;
    setLink("lost");
    status(error.message, true);
    retryConnection.hidden = false;
    resetHistory();
  } finally {
    if (generation === workspaceGeneration) controls();
  }
}

// 发送期间按钮被禁用会丢失焦点；结束后在桌面端把焦点交还给下一步操作。
function restoreFocus() {
  const active = document.activeElement;
  if ((active && active !== document.body) || !finePointer.matches) return;
  (pending && !send.disabled ? send : message).focus({preventScroll: true});
}

compose.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy || !connected || !message.value.trim()) return;
  const generation = workspaceGeneration;
  pending ??= {request_id: crypto.randomUUID(), message: message.value};
  busy = true;
  status("正在等待最终回复…");
  controls();
  try {
    const turn = await request("/api/turn", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(pending)
    });
    if (generation !== workspaceGeneration) return;
    showTurn(turn, true);
    resetHistory();
    pending = null;
    message.value = "";
    status("已收到最终回复。");
  } catch (error) {
    if (generation !== workspaceGeneration) return;
    if (error.status === 409) {
      await connect(error.message);
    } else {
      if ([400, 413].includes(error.status)) pending = null;
      status(error.message, true);
    }
  } finally {
    if (generation === workspaceGeneration) {
      busy = false;
      controls();
      restoreFocus();
    }
  }
});

// 输入区吸底时会遮住页面底部；把它的高度交给 CSS 的 scroll-padding。
new ResizeObserver(([entry]) => {
  document.documentElement.style.setProperty("--dock-h", Math.ceil(entry.target.offsetHeight) + "px");
}).observe(document.querySelector(".compose-dock"));

message.addEventListener("input", controls);
message.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
  event.preventDefault();
  if (!send.disabled) compose.requestSubmit();
});
retryConnection.addEventListener("click", () => connect(RECONNECTED_NOTICE));
connect();
