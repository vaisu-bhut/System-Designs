/* Capstone chat UI.
 *
 * Talks to the gateway: POST /v1/chat (server-sent events), GET /v1/status
 * (the live system panel), /v1/conversations and /v1/memory (DynamoDB, when
 * the deployment has it). No framework and no third-party code. Model output
 * reaches the page only through Markdown.render (which escapes everything) or
 * textContent, under a strict Content-Security-Policy.
 *
 * Every gateway outcome has a planned presentation: the queue position while
 * waiting, the pool that answers, a visible restart when a pool fails mid-
 * answer ("reset"), an automatic retry with a countdown for 429 and 503 that
 * honours Retry-After, and plain-language errors for everything else.
 *
 * Conversations live in this browser (localStorage) and are sent whole with
 * each request (client_history), so stop, edit and regenerate stay exact; the
 * gateway also keeps a copy in DynamoDB under the user's ID when it can.
 */
(() => {
  "use strict";

  // ------------------------------------------------------------------ config
  const API = { chat: "/v1/chat", status: "/v1/status", conversations: "/v1/conversations", memory: "/v1/memory" };
  const LENGTHS = [["Short", 256], ["Medium", 512], ["Long", 1024]];
  const MAX_AUTO_RETRIES = 3;
  const STORE_PREFIX = "capstone.";

  // ------------------------------------------------------------------- icons
  const ICONS = {
    plus: '<path d="M12 5v14M5 12h14"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
    sidebar: '<rect x="3.5" y="4.5" width="17" height="15" rx="3"/><path d="M9.5 4.5v15"/>',
    pulse: '<path d="M3 12h4l2.5-7 5 14 2.5-7h4"/>',
    gear: '<path d="M4.5 7h8M16.5 7h3M4.5 12h2M10.5 12h9M4.5 17h10M18.5 17h1"/><circle cx="14.5" cy="7" r="2"/><circle cx="8.5" cy="12" r="2"/><circle cx="16.5" cy="17" r="2"/>',
    bookmark: '<path d="M7 4.5h10a1 1 0 0 1 1 1V20l-6-3.6L6 20V5.5a1 1 0 0 1 1-1z"/>',
    x: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    arrowUp: '<path d="M12 19V5.5M6.5 11 12 5.5l5.5 5.5"/>',
    arrowDown: '<path d="M12 5v13.5M6.5 13 12 18.5l5.5-5.5"/>',
    stop: '<rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" stroke="none"/>',
    sparkle: '<path d="M12 3.5 13.7 9a2 2 0 0 0 1.3 1.3l5.5 1.7-5.5 1.7a2 2 0 0 0-1.3 1.3L12 20.5 10.3 15A2 2 0 0 0 9 13.7L3.5 12 9 10.3A2 2 0 0 0 10.3 9z"/>',
    copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2.5"/><path d="M15.5 8.5V6A1.5 1.5 0 0 0 14 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    retry: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
    edit: '<path d="M4.5 19.5h4l10-10a2.8 2.8 0 0 0-4-4l-10 10z"/><path d="m13.5 6.5 4 4"/>',
    trash: '<path d="M4.5 7h15M10 11v6M14 11v6M6.5 7l1 12a1.5 1.5 0 0 0 1.5 1.4h6a1.5 1.5 0 0 0 1.5-1.4l1-12M9.5 7V4.5h5V7"/>',
    chevL: '<path d="m14.5 6-6 6 6 6"/>',
    chevR: '<path d="m9.5 6 6 6-6 6"/>',
    alert: '<path d="M12 4.5 3.2 19.5h17.6z"/><path d="M12 10v4.5M12 17v.4"/>',
    info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8v.4"/>',
    clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    shield: '<path d="M12 3.5 5 6.5v5c0 4.3 3 7.5 7 9 4-1.5 7-4.7 7-9v-5z"/>',
    cloud: '<path d="M7.5 18.5h9.5a4 4 0 0 0 .6-8A5.5 5.5 0 0 0 7 9.6a4.5 4.5 0 0 0 .5 8.9z"/>',
    chart: '<path d="M4.5 19.5h15M7.5 16v-5M12 16V7.5M16.5 16v-3"/>',
    code: '<path d="m8.5 8-4 4 4 4M15.5 8l4 4-4 4M13.5 5.5l-3 13"/>',
    table: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M3.5 10h17M3.5 14.5h17M10 10v9"/>',
    list: '<path d="M9.5 7h10M9.5 12h10M9.5 17h10M4.5 7h.5M4.5 12h.5M4.5 17h.5"/>',
    layers: '<path d="m12 4 8.5 4.5L12 13 3.5 8.5z"/><path d="m3.5 12.5 8.5 4.5 8.5-4.5"/>',
    scissors: '<path d="M4.5 12h15M8 8.5 4.5 12 8 15.5M16 8.5l3.5 3.5-3.5 3.5"/>',
    recover: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  };
  const svg = (name) =>
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
    (ICONS[name] || "") + "</svg>";

  function icon(name, extraClass) {
    const span = document.createElement("span");
    span.className = "icon" + (extraClass ? " " + extraClass : "");
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = svg(name);          // static markup from ICONS only
    return span;
  }

  function brandMark() {
    const span = document.createElement("span");
    span.className = "brand-mark";
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = '<svg viewBox="0 0 32 32"><rect class="brand-bg" width="32" height="32" rx="8"/><path class="brand-fg" d="M9 11h14M9 16h10M9 21h6"/></svg>';
    return span;
  }

  // ----------------------------------------------------------------- helpers
  const $ = (id) => document.getElementById(id);
  const now = () => performance.now();

  /** Create an element. Strings become text nodes; never parsed as HTML. */
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k === "onclick") node.addEventListener("click", v);
        else node.setAttribute(k, v === true ? "" : String(v));
      }
    }
    for (const c of children.flat()) {
      if (c == null || c === false) continue;
      node.append(c.nodeType ? c : String(c));
    }
    return node;
  }

  function iconBtn(name, label, onClick) {
    const b = el("button", { class: "icon-btn", type: "button", "aria-label": label, title: label });
    b.append(icon(name));
    b.addEventListener("click", () => onClick(b));
    return b;
  }

  const md = (text) => (window.Markdown ? window.Markdown.render(text) : "<p>" + escapeText(text) + "</p>");
  const escapeText = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  function randomHex(bytes) {
    const b = new Uint8Array(bytes);
    crypto.getRandomValues(b);            // works without a secure context, unlike randomUUID
    return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  }

  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const fmtNum = (n, d = 0) =>
    n == null || Number.isNaN(Number(n)) ? "–" : Number(n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  const fmtMs = (ms) => (ms == null ? "–" : ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(ms < 10000 ? 2 : 1) + " s");
  const fmtS = (s) => (s == null ? "–" : fmtMs(s * 1000));
  const fmtRel = (ms) => (ms < 1000 ? "+" + Math.round(ms) + " ms" : "+" + (ms / 1000).toFixed(2) + " s");
  function fmtDuration(s) {
    if (s == null) return "–";
    if (s < 90) return Math.round(s) + " s";
    if (s < 5400) return Math.round(s / 60) + " min";
    return (s / 3600).toFixed(1) + " h";
  }

  // ----------------------------------------------------------------- storage
  const store = {
    get(key, fallback) {
      try {
        const v = localStorage.getItem(STORE_PREFIX + key);
        return v == null ? fallback : JSON.parse(v);
      } catch (e) {
        return fallback;
      }
    },
    set(key, value) {
      try {
        localStorage.setItem(STORE_PREFIX + key, JSON.stringify(value));
        return true;
      } catch (e) {
        toast("Couldn't save on this device: browser storage is full or turned off.");
        return false;
      }
    },
    del(key) {
      try { localStorage.removeItem(STORE_PREFIX + key); } catch (e) { /* ignore */ }
    },
  };

  // ---------------------------------------------------------------- settings
  const settings = Object.assign(
    { userId: "", maxTokens: 512, temperature: 0.7, thinking: false, theme: "system", font: "serif", panel: false, sidebar: true },
    store.get("settings", {})
  );
  const ID_RE = /^[\w.@-]{1,64}$/;
  // An ID is the only key to its chats and memory (the API has no login), so a
  // generated one is 128 random bits: as hard to guess as an AES key.
  const newUserId = () => "user-" + randomHex(16);
  if (!ID_RE.test(settings.userId || "")) settings.userId = newUserId();
  const saveSettings = () => store.set("settings", settings);
  saveSettings();

  // ------------------------------------------------------------------- state
  const S = {
    index: store.get("index", []),     // [{id, title, updated, remote}]
    conv: null,                        // the open conversation
    busy: null,                        // {conv, msg, controller, retryTimer, tick}
    status: null,
    statusAt: 0,
    statusOk: null,
    limits: { max_tokens_cap: 1024, max_messages: 100, max_message_chars: 32000, max_total_chars: 64000, context_tokens: 2048 },
    storage: false,
    poolInfo: {},                      // name -> {label, idx}
  };
  const nodes = new Map();             // message id -> {root, content, thinkBody, ...}

  // DOM
  const app = $("app"), thread = $("thread"), emptyEl = $("empty"), scroller = $("scroller"), input = $("input");
  const sendBtn = $("send"), counter = $("counter"), composerBox = $("composerBox"), busyNote = $("busyNote");
  const convList = $("convList"), search = $("search"), convTitle = $("convTitle"), jump = $("jump");
  const panel = $("panel"), statusDot = $("statusDot"), modelName = $("modelName"), modelPill = $("modelPill");
  const announcer = $("announcer"), toastEl = $("toast");

  // ------------------------------------------------------------ conversations
  const cur = (m) => m.versions[m.v];
  const newGen = () => ({ content: "", thinking: "", state: "pending", error: null, stats: null, trace: [], pool: null,
    notices: [], t0: 0, firstAt: 0, thinkStart: 0, thinkMs: 0, queue: null, autoRetries: 0, requestId: "", ui: {} });
  const userMsg = (text) => ({ id: "m" + randomHex(6), role: "user", content: text, at: Date.now() });
  const assistantMsg = () => ({ id: "m" + randomHex(6), role: "assistant", versions: [newGen()], v: 0, at: Date.now() });
  const newConv = () => ({ id: "c_" + randomHex(6), title: "New chat", created: Date.now(), updated: Date.now(), messages: [] });

  function titleFrom(text) {
    const line = text.trim().split("\n")[0].replace(/\s+/g, " ");
    return line.length > 48 ? line.slice(0, 47).trimEnd() + "…" : line || "New chat";
  }

  function loadConv(id) {
    const conv = store.get("conv." + id, null);
    if (!conv || !Array.isArray(conv.messages)) return null;
    // An answer cut off by a reload or a closed tab: settle it.
    for (const m of conv.messages) {
      if (m.role !== "assistant" || !Array.isArray(m.versions)) continue;
      for (const g of m.versions) {
        if (["pending", "queued", "starting", "streaming"].includes(g.state)) {
          g.state = g.content ? "stopped" : "error";
          if (!g.content) g.error = { kind: "network", title: "Interrupted", text: "The page was closed or reloaded before the answer finished." };
        }
      }
      m.v = clamp(m.v | 0, 0, m.versions.length - 1);
    }
    return conv;
  }

  function saveConv(conv) {
    conv.updated = Date.now();
    store.set("conv." + conv.id, conv);
    const entry = S.index.find((e) => e.id === conv.id);
    if (entry) Object.assign(entry, { title: conv.title, updated: conv.updated, remote: false });
    else S.index.unshift({ id: conv.id, title: conv.title, updated: conv.updated });
    S.index.sort((a, b) => b.updated - a.updated);
    store.set("index", S.index);
    renderConvList();
  }

  let saveTimer = 0;
  function scheduleSave(conv) {
    if (saveTimer) return;
    saveTimer = setTimeout(() => { saveTimer = 0; store.set("conv." + conv.id, conv); }, 1500);
  }

  /** The conversation to send: finished turns only, newest first within the request limits. */
  function buildContext(conv, upto) {
    const msgs = [];
    for (const m of conv.messages) {
      if (m === upto) break;
      if (m.role === "user") msgs.push({ role: "user", content: m.content });
      else {
        const g = cur(m);
        if (g.content && (g.state === "done" || g.state === "stopped")) msgs.push({ role: "assistant", content: g.content });
      }
    }
    const L = S.limits;
    const maxChars = Math.floor(L.max_total_chars * 0.9);
    const kept = [];
    let chars = 0;
    for (let i = msgs.length - 1; i >= 0; i--) {
      const c = msgs[i].content.length;
      if (kept.length && (kept.length >= L.max_messages || chars + c > maxChars)) break;
      kept.unshift(msgs[i]);
      chars += c;
    }
    while (kept.length > 1 && kept[0].role !== "user") kept.shift();
    return kept;
  }

  // --------------------------------------------------------------- sending
  /** Tokens for a request. Reasoning counts against max_tokens too, so with
   *  Thinking on the request gets extra room, and the gateway ends the
   *  reasoning at `think` tokens so the answer always keeps its share. */
  function tokenBudget() {
    const cap = S.limits.max_tokens_cap;
    const want = settings.maxTokens;
    if (!settings.thinking) return { max: Math.max(16, Math.min(want, cap)), think: 0 };
    const max = Math.max(16, Math.min(Math.max(want * 2, want + 512), cap));
    return { max, think: Math.max(max - want, Math.floor(max / 2)) };
  }

  async function send(text) {
    text = String(text || "").replace(/\s+$/, "");
    if (!text.trim() || S.busy) return;
    if (text.length > S.limits.max_message_chars) {
      toast("That message is longer than " + fmtNum(S.limits.max_message_chars) + " characters.");
      return;
    }
    if (!S.conv) S.conv = newConv();
    const conv = S.conv;
    if (!conv.messages.length && !conv.titleSet) conv.title = titleFrom(text);
    conv.messages.push(userMsg(text));
    const a = assistantMsg();
    conv.messages.push(a);
    input.value = "";
    autosize(input);
    saveConv(conv);
    renderThread(true);
    pinToBottom();
    await generate(conv, a);
  }

  function beginBusy(conv, msg) {
    S.busy = { conv, msg, controller: null, retryTimer: 0, tick: 0 };
    updateComposer();
    renderConvList();
  }

  function endBusy() {
    if (!S.busy) return;
    clearTimeout(S.busy.retryTimer);
    clearInterval(S.busy.tick);
    S.busy = null;
    updateComposer();
    renderConvList();
  }

  const isBusy = (msg) => !!(S.busy && S.busy.msg === msg);

  function trace(gen, k, text, pool) {
    gen.trace.push({ t: Math.max(0, Math.round(now() - gen.t0)), k, text, pool: pool || null });
  }

  async function generate(conv, msg) {
    if (!isBusy(msg)) beginBusy(conv, msg);
    const gen = cur(msg);
    const controller = new AbortController();
    S.busy.controller = controller;
    S.busy.retryTimer = 0;
    clearInterval(S.busy.tick);
    if (!gen.t0 || !gen.trace.length) { gen.t0 = now(); gen.trace = []; }
    Object.assign(gen, { state: "pending", error: null, content: "", thinking: "", stats: null, queue: null,
      firstAt: 0, thinkStart: 0, thinkMs: 0, recovering: false, notices: [], sawQueued: false });
    trace(gen, "sent", gen.autoRetries ? "Retry " + gen.autoRetries + " of " + MAX_AUTO_RETRIES + " sent" : "Sent to the gateway");
    paint(msg);

    const budget = tokenBudget();
    const body = {
      messages: buildContext(conv, msg),
      max_tokens: budget.max,
      stream: true,
      user_id: settings.userId,
      conversation_id: conv.id,
      client_history: true,
      enable_thinking: !!settings.thinking,
      temperature: settings.temperature,
    };
    if (settings.thinking) body.thinking_budget = budget.think;
    gen.maxTokens = body.max_tokens;
    let failure = null;
    let finished = false;
    try {
      const res = await fetch(API.chat, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      gen.requestId = res.headers.get("X-Request-Id") || gen.requestId;
      if (!res.ok) {
        failure = describeError(res.status, await readJson(res), res.headers.get("Retry-After"), false);
      } else {
        await readSSE(res.body, (ev) => {
          const r = onEvent(conv, msg, ev);
          if (r === "done") finished = true;
          else if (r) failure = r;
        });
        if (!finished && !failure) failure = describeError(0, { error: "stream_cut" });
      }
    } catch (err) {
      if (controller.signal.aborted) {
        finishStopped(conv, msg);
        return;
      }
      failure = describeError(0, { error: "network" });
    }
    if (isBusy(msg)) S.busy.controller = null;
    if (failure) handleFailure(conv, msg, failure);
    else finishDone(conv, msg);
  }

  async function readJson(res) {
    try { return await res.json(); } catch (e) { return {}; }
  }

  /** Read a server-sent-events body; call onEvent for each JSON data payload. */
  async function readSSE(body, onEvent) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    const handle = (block) => {
      const data = block.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).replace(/^ /, "")).join("\n");
      if (!data || data === "[DONE]") return;      // comments (": keep-alive") have no data
      let obj = null;
      try { obj = JSON.parse(data); } catch (e) { return; }
      if (obj && typeof obj === "object") onEvent(obj);
    };
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        handle(buf.slice(0, idx));
        buf = buf.slice(idx + 2);
      }
    }
    buf += decoder.decode();
    if (buf.trim()) handle(buf);
  }

  function markFirst(gen) {
    if (!gen.firstAt) {
      gen.firstAt = now();
      gen.recovering = false;
      trace(gen, "first", "First token", gen.pool);
    }
  }

  function onEvent(conv, msg, ev) {
    const gen = cur(msg);
    switch (ev.type) {
      case "queued":
        gen.state = "queued";
        gen.queue = { position: ev.position, eta: Number(ev.eta_s) || 0, at: Date.now(), first: gen.queue ? gen.queue.first : Date.now() };
        if (!gen.sawQueued) {
          gen.sawQueued = true;
          trace(gen, "queued", "Waiting for a free slot (#" + ev.position + " in line, about " + fmtS(ev.eta_s) + ")");
          announce("Waiting for a free slot. Number " + ev.position + " in line.");
        }
        paint(msg);
        return null;
      case "start": {
        gen.state = "starting";
        gen.pool = ev.pool;
        gen.queue = null;
        const waited = Number(ev.queue_ms) || 0;
        trace(gen, "start", "Started on the " + poolLabel(ev.pool) + " pool" + (waited > 50 ? " after " + fmtMs(waited) + " in line" : "") +
          (ev.attempt > 1 ? " (attempt " + ev.attempt + ")" : ""), ev.pool);
        paint(msg);
        return null;
      }
      case "thinking":
        markFirst(gen);
        if (!gen.thinkStart) gen.thinkStart = now();
        gen.state = "streaming";
        gen.thinking += ev.text || "";
        queuePaint(msg, conv);
        return null;
      case "delta":
        markFirst(gen);
        if (gen.thinkStart && !gen.thinkMs) gen.thinkMs = now() - gen.thinkStart;
        gen.state = "streaming";
        gen.content += ev.text || "";
        queuePaint(msg, conv);
        return null;
      case "reset":
        gen.content = "";
        gen.thinking = "";
        gen.firstAt = 0;
        gen.thinkStart = 0;
        gen.thinkMs = 0;
        gen.state = "starting";
        gen.recovering = true;
        gen.notices.push({ kind: "reset", pool: ev.pool || gen.pool });
        trace(gen, "reset", "The " + poolLabel(ev.pool || gen.pool) + " pool failed mid-answer; starting over on another pool", ev.pool);
        announce("The server failed mid-answer. Starting over on another pool.");
        paint(msg);
        return null;
      case "error":
        return describeError(ev.status || (ev.error === "blocked" ? 400 : 500), ev, ev.retry_after_seconds, true);
      case "done":
        gen.stats = ev;
        return "done";
      default:
        return null;
    }
  }

  function describeError(status, data, retryAfter, midStream) {
    data = data || {};
    const code = data.error || (status ? "http_" + status : "network");
    const e = {
      code, status, detail: String(data.detail || data.reason || ""), requestId: data.request_id || "",
      retryAfter: Number(data.retry_after_seconds || retryAfter || 0) || 0, retryable: false, kind: "error",
      title: "Something went wrong", text: "",
    };
    switch (code) {
      case "overloaded":
        return Object.assign(e, { kind: "busy", retryable: true, title: "Every slot is busy",
          text: "All decode slots are answering other people and the line is full, so the gateway said no right away instead of making you wait in a queue that would not move in time." });
      case "rate_limited":
        return Object.assign(e, { kind: "limit", retryable: true, title: "You've used your token budget for the moment",
          text: "Each ID gets a budget of tokens per minute that refills continuously." });
      case "unavailable":
        return Object.assign(e, { kind: "down", retryable: true, title: "The model is unavailable right now",
          text: "No inference server is reachable. The gateway is waiting for one to come back." });
      case "blocked":
        return Object.assign(e, { kind: "safety" }, midStream
          ? { title: "Answer stopped by the safety filter", text: "The output filter stopped this answer partway through." }
          : { title: "Blocked by the safety filter", text: "This message matched the input safety rules, so it was not sent to the model." });
      case "context_length_exceeded":
        return Object.assign(e, { kind: "input", title: "That message is too long", text: "It does not fit the model's context window. Shorten it and try again." });
      case "max_tokens_exceeded":
      case "invalid_request":
      case "request_too_large":
        return Object.assign(e, { kind: "input", title: "The gateway didn't accept this request", text: "" });
      case "network":
        return Object.assign(e, { kind: "network", retryable: true, retryAfter: 3, title: "Can't reach the server",
          text: "Check your connection. Nothing was lost." });
      case "stream_cut":
        return Object.assign(e, { kind: "network", title: "The connection dropped mid-answer", text: "The stream ended before the answer finished." });
      default:
        if (status === 429 || status === 503) {
          return Object.assign(e, { kind: "busy", retryable: true, title: "The service is busy", text: "" });
        }
        return Object.assign(e, { text: "The gateway returned an unexpected error." });
    }
  }

  function handleFailure(conv, msg, err) {
    const gen = cur(msg);
    if (err.kind === "safety") gen.content = "";
    gen.state = "error";
    gen.error = err;
    trace(gen, "error", err.title + (err.status ? " (HTTP " + err.status + ")" : ""));
    announce(err.title);
    if (err.retryable && gen.autoRetries < MAX_AUTO_RETRIES && isBusy(msg)) {
      gen.autoRetries += 1;
      const waitS = clamp(err.retryAfter || 2, 1, 60) + Math.random() * 0.8;   // jitter: retries don't arrive together
      err.retryAt = Date.now() + waitS * 1000;
      S.busy.retryTimer = setTimeout(() => {
        if (!isBusy(msg)) return;
        S.busy.retryTimer = 0;
        clearInterval(S.busy.tick);
        generate(conv, msg);
      }, waitS * 1000);
      S.busy.tick = setInterval(() => updateCountdown(msg), 250);
      paint(msg);
      saveConv(conv);
      return;
    }
    endBusy();
    paint(msg);
    saveConv(conv);
  }

  function finishDone(conv, msg) {
    const gen = cur(msg);
    const s = gen.stats || {};
    gen.state = "done";
    if (gen.thinkStart && !gen.thinkMs) gen.thinkMs = now() - gen.thinkStart;
    if (s.pool) gen.pool = s.pool;
    trace(gen, "done", "Done: " + fmtNum(s.output_tokens) + " tokens" + (s.tokens_per_second ? " at " + fmtNum(s.tokens_per_second, 1) + " tok/s" : "") +
      (s.finish_reason ? " (" + finishLabel(s.finish_reason) + ")" : ""), gen.pool);
    if (s.context_dropped) gen.notices.push({ kind: "context", n: s.context_dropped });
    if (s.finish_reason === "length") gen.notices.push({ kind: "length", tokens: gen.maxTokens || tokenBudget().max });
    endBusy();
    saveConv(conv);
    paint(msg);
    announce("Answer complete.");
  }

  function finishStopped(conv, msg) {
    const gen = cur(msg);
    gen.state = "stopped";
    if (gen.thinkStart && !gen.thinkMs) gen.thinkMs = now() - gen.thinkStart;
    trace(gen, "stopped", "Stopped by you");
    endBusy();
    saveConv(conv);
    paint(msg);
    announce("Stopped.");
  }

  function finishLabel(r) {
    return { stop: "finished", length: "length limit", deadline: "time limit", safety: "safety filter" }[r] || r;
  }

  function stopGenerating() {
    const b = S.busy;
    if (!b) return;
    if (b.controller) {
      b.controller.abort();             // the gateway sees the disconnect and frees the slot
      return;
    }
    const g = cur(b.msg);               // waiting to retry: cancel the retry, keep the error
    if (g.error) g.error.retryAt = 0;
    trace(g, "stopped", "Automatic retry cancelled");
    endBusy();
    paint(b.msg);
    saveConv(b.conv);
  }

  function retryNow(msg) {
    if (!isBusy(msg) || !S.busy.retryTimer) return;
    clearTimeout(S.busy.retryTimer);
    clearInterval(S.busy.tick);
    S.busy.retryTimer = 0;
    generate(S.busy.conv, msg);
  }

  function retry(msg) {
    if (S.busy || !S.conv) return;
    msg.versions[msg.v] = newGen();
    generate(S.conv, msg);
  }

  function regenerate(msg) {
    if (S.busy || !S.conv) return;
    const g = cur(msg);
    if (g.state === "error" && !g.content) msg.versions[msg.v] = newGen();
    else {
      msg.versions.push(newGen());
      msg.v = msg.versions.length - 1;
    }
    saveConv(S.conv);
    generate(S.conv, msg);
  }

  function switchVersion(msg, delta) {
    if (isBusy(msg)) return;
    msg.v = clamp(msg.v + delta, 0, msg.versions.length - 1);
    saveConv(S.conv);
    paint(msg);
  }

  function submitEdit(msg, text) {
    text = String(text || "").replace(/\s+$/, "");
    if (!text.trim() || S.busy || !S.conv) return;
    const conv = S.conv;
    const idx = conv.messages.indexOf(msg);
    if (idx < 0) return;
    msg.content = text;
    conv.messages = conv.messages.slice(0, idx + 1);
    if (idx === 0 && !conv.titleSet) conv.title = titleFrom(text);
    const a = assistantMsg();
    conv.messages.push(a);
    saveConv(conv);
    renderThread(true);
    pinToBottom();
    generate(conv, a);
  }

  // --------------------------------------------------------------- rendering
  function poolLabel(name) {
    if (!name) return "unknown";
    const info = S.poolInfo[name];
    return name.length <= 4 ? name.toUpperCase() : info && info.label ? info.label : name;
  }

  function poolClass(name) {
    const info = S.poolInfo[name];
    const idx = info ? info.idx : /gpu|primary/i.test(name || "") ? 0 : /cpu|fallback/i.test(name || "") ? 1 : 2;
    return "pool-c" + (idx % 3);
  }

  function poolBadge(name) {
    const info = S.poolInfo[name];
    return el("span", { class: "pool-badge " + poolClass(name), title: "Answered by the " + (info ? info.label : name) + " pool", text: poolLabel(name) });
  }

  function renderThread(animateLast) {
    nodes.clear();
    thread.replaceChildren();
    const conv = S.conv;
    const empty = !conv || !conv.messages.length;
    emptyEl.hidden = !empty;
    thread.hidden = empty;
    const title = empty ? "New chat" : conv.title;
    convTitle.textContent = title;
    document.title = (empty ? "Capstone" : title + " · Capstone");
    if (empty) return;
    const n = conv.messages.length;
    conv.messages.forEach((m, i) => {
      const node = m.role === "user" ? buildUser(m) : buildAssistant(m, i === n - 1);
      if (animateLast && i >= n - 2) node.classList.add("appear");
      thread.append(node);
    });
    updateComposer();
  }

  function paint(msg) {
    const refs = nodes.get(msg.id);
    if (!refs || !refs.root.isConnected || !S.conv) return;
    const msgs = S.conv.messages;
    const fresh = msg.role === "user" ? buildUser(msg) : buildAssistant(msg, msgs[msgs.length - 1] === msg);
    refs.root.replaceWith(fresh);
    maybeAutoScroll();
  }

  // Token updates are painted at most once per frame.
  const paintQueue = new Set();
  let rafId = 0;
  function queuePaint(msg, conv) {
    paintQueue.add(msg);
    scheduleSave(conv);
    if (!rafId) rafId = requestAnimationFrame(flushPaint);
  }
  function flushPaint() {
    rafId = 0;
    for (const msg of paintQueue) paintTokens(msg);
    paintQueue.clear();
    maybeAutoScroll();
  }
  function paintTokens(msg) {
    const refs = nodes.get(msg.id);
    if (!refs || !refs.root.isConnected) return;
    const gen = cur(msg);
    if (refs.mode !== gen.state || (gen.thinking && !refs.thinkBody) || (gen.content && refs.hasStatus) ||
        (gen.content && refs.thinkingNow)) {
      paint(msg);
      return;
    }
    if (refs.thinkBody) {
      refs.thinkBody.innerHTML = md(gen.thinking);
      refs.thinkBody.scrollTop = refs.thinkBody.scrollHeight;
    }
    if (gen.content) {
      refs.content.innerHTML = md(gen.content);
      addCaret(refs.content);
    }
  }

  function addCaret(root) {
    let node = root;
    while (node.lastElementChild) {
      const last = node.lastElementChild;
      if (last.classList.contains("codeblock")) { node = last.querySelector("code") || last; break; }
      if (/^(PRE|TABLE|HR|BR|DIV)$/.test(last.tagName)) break;
      node = last;
    }
    node.append(el("span", { class: "caret", "aria-hidden": "true" }));
  }

  function buildUser(msg) {
    const root = el("article", { class: "msg msg-user", "data-id": msg.id, "aria-label": "Your message" });
    root.append(el("div", { class: "bubble", text: msg.content }));
    root.append(el("div", { class: "msg-actions" },
      iconBtn("copy", "Copy message", (b) => copyWithFeedback(b, msg.content)),
      iconBtn("edit", "Edit message", () => startEdit(msg))));
    nodes.set(msg.id, { root });
    return root;
  }

  function startEdit(msg) {
    if (S.busy) { toast("Wait for the answer to finish, or stop it first."); return; }
    const refs = nodes.get(msg.id);
    if (!refs) return;
    const ta = el("textarea", { "aria-label": "Edit your message" });
    ta.value = msg.content;
    const idx = S.conv.messages.indexOf(msg);
    const later = S.conv.messages.length - idx - 1;
    const box = el("div", { class: "edit-box" }, ta,
      el("div", { class: "edit-row" },
        later > 1 ? el("p", { class: "help", text: "Sending replaces everything after this message." }) : null,
        el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => renderThread() }),
        el("button", { class: "btn btn-primary", type: "button", text: "Send", onclick: () => submitEdit(msg, ta.value) })));
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submitEdit(msg, ta.value); }
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); renderThread(); }
    });
    ta.addEventListener("input", () => autosize(ta, 400));
    refs.root.replaceChildren(box);
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
    autosize(ta, 400);
  }

  function buildAssistant(msg, last) {
    const gen = cur(msg);
    const busy = isBusy(msg);
    const root = el("article", { class: "msg msg-assistant" + (last ? " last" : ""), "data-id": msg.id, "aria-label": "Answer" });
    const refs = { root, mode: gen.state };
    root.append(el("div", { class: "avatar" + (busy && !S.busy.retryTimer ? " working" : "") }, brandMark()));

    if (gen.thinking) {
      const thinkingNow = busy && gen.state === "streaming" && !gen.content;
      const d = el("details", { class: "thinking" });
      gen.ui = gen.ui || {};
      // Open while the model is thinking, closed once it answers, unless the
      // reader chose otherwise. (Setting d.open fires "toggle" too: skip that one.)
      const initial = gen.ui.thinkOpen != null ? gen.ui.thinkOpen : thinkingNow;
      d.open = initial;
      let ownEvent = initial;
      d.addEventListener("toggle", () => {
        if (ownEvent) { ownEvent = false; if (d.open === initial) return; }
        gen.ui.thinkOpen = d.open;
      });
      const label = thinkingNow ? "Thinking…" : gen.thinkMs ? "Thought for " + fmtMs(gen.thinkMs) : "Thoughts";
      d.append(el("summary", null, icon("chevR", "chev"), el("span", { class: thinkingNow ? "shimmer" : "", text: label })));
      const body = el("div", { class: "thinking-body" });
      body.innerHTML = md(gen.thinking);
      d.append(body);
      root.append(d);
      refs.thinkBody = body;
      refs.thinkingNow = thinkingNow;
    }

    if (busy && !gen.content && gen.state !== "error" && !(gen.state === "streaming" && gen.thinking)) {
      root.append(buildStatus(gen, refs));
      refs.hasStatus = true;
    }

    const content = el("div", { class: "content" });
    if (gen.content) {
      content.innerHTML = md(gen.content);
      if (busy && gen.state === "streaming") addCaret(content);
    }
    root.append(content);
    refs.content = content;

    const notices = buildNotices(msg, gen, last, busy);
    if (notices) root.append(notices);
    if (gen.state === "error" && gen.error) root.append(buildError(msg, gen, last, refs));

    if (!busy) {
      const foot = el("div", { class: "msg-foot" });
      const actions = el("div", { class: "msg-actions" });
      if (gen.content) actions.append(iconBtn("copy", "Copy answer", (b) => copyWithFeedback(b, gen.content)));
      // An error without an answer has its own "Try again" (or nothing to retry).
      if (last && !S.busy && !(gen.state === "error" && !gen.content)) {
        actions.append(iconBtn("retry", "Regenerate", () => regenerate(msg)));
      }
      if (actions.childNodes.length) foot.append(actions);
      if (msg.versions.length > 1) {
        const prev = iconBtn("chevL", "Previous version", () => switchVersion(msg, -1));
        const next = iconBtn("chevR", "Next version", () => switchVersion(msg, 1));
        prev.disabled = msg.v === 0;
        next.disabled = msg.v === msg.versions.length - 1;
        foot.append(el("div", { class: "versions", role: "group", "aria-label": "Answer versions" },
          prev, el("span", { text: msg.v + 1 + " / " + msg.versions.length }), next));
      }
      const meta = buildMeta(gen);
      if (meta) foot.append(meta);
      if (foot.childNodes.length) root.append(foot);
    }
    if (gen.trace.length) root.append(buildTrace(gen));
    nodes.set(msg.id, refs);
    return root;
  }

  function buildStatus(gen, refs) {
    const wrap = el("div", { class: "status-line" + (gen.recovering ? " recovering" : ""), role: "status" });
    let text = "Connecting…";
    let meta = "";
    if (gen.recovering) {
      const failed = gen.notices.length ? gen.notices[gen.notices.length - 1].pool : null;
      text = "The " + poolLabel(failed) + " pool failed mid-answer. Starting over" + (gen.state === "starting" && gen.pool && gen.pool !== failed ? " on " + poolLabel(gen.pool) : "") + "…";
    } else if (gen.state === "queued" && gen.queue) {
      text = "Waiting for a free slot";
      meta = queueMeta(gen.queue);
    } else if (gen.state === "starting") {
      text = "Starting on the " + poolLabel(gen.pool) + " pool…";
    }
    const t = el("div", { class: "status-text" }, el("span", { class: "shimmer", text }));
    const m = el("span", { class: "status-meta", text: meta });
    t.append(m);
    wrap.append(t);
    refs.statusMeta = m;
    if (gen.state === "queued") {
      const bar = el("div", { class: "progress" + (gen.queue && gen.queue.eta ? " determinate" : "") }, el("span"));
      refs.progress = bar;
      updateQueueProgress(gen, refs);
      wrap.append(bar);
    }
    return wrap;
  }

  function queueMeta(q) {
    const left = Math.max(0, q.eta - (Date.now() - q.at) / 1000);
    return "#" + q.position + " in line" + (q.eta ? " · about " + Math.max(1, Math.round(left)) + " s" : "");
  }

  function updateQueueProgress(gen, refs) {
    const q = gen.queue;
    if (!q || !refs.progress || !q.eta) return;
    const waited = (Date.now() - q.first) / 1000;
    const left = Math.max(0, q.eta - (Date.now() - q.at) / 1000);
    const frac = clamp(waited / Math.max(0.1, waited + left), 0.03, 0.97);
    refs.progress.firstChild.style.width = (frac * 100).toFixed(1) + "%";   // CSSOM: allowed by the CSP
  }

  function buildNotices(msg, gen, last, busy) {
    const list = el("div", { class: "notices" });
    const add = (iconName, cls, text, action) =>
      list.append(el("div", { class: "notice " + cls }, icon(iconName), el("span", { text }), action || null));
    if (!busy) {
      for (const n of gen.notices) {
        if (n.kind === "reset") {
          add("recover", "recovered", "Recovered: the " + poolLabel(n.pool) + " pool failed mid-answer, so the gateway restarted it" +
            (gen.pool && gen.pool !== n.pool ? " on the " + poolLabel(gen.pool) + " pool." : "."));
        } else if (n.kind === "context") {
          add("layers", "", n.n + " older message" + (n.n === 1 ? " was" : "s were") + " left out to fit the model's context window.");
        } else if (n.kind === "length" && gen.state === "done" && !gen.content && gen.thinking) {
          add("scissors", "", "Thinking used the whole " + fmtNum(n.tokens) + "-token budget before any answer. " +
            "Regenerate with a longer length, or turn Thinking off.");
        } else if (n.kind === "length" && gen.state === "done") {
          const action = last && !S.busy ? el("button", { class: "link-btn", type: "button", text: "Continue", onclick: () => send("Continue.") }) : null;
          add("scissors", "", "Stopped at the " + fmtNum(n.tokens) + "-token length limit.", action);
        }
      }
      if (gen.state === "stopped") add("info", "", gen.content ? "You stopped this answer." : "You stopped this before the answer started.");
    }
    return list.childNodes.length ? list : null;
  }

  function buildError(msg, gen, last, refs) {
    const e = gen.error;
    const card = el("div", { class: "err-card " + (e.kind || "error"), role: "alert" });
    card.append(icon(e.kind === "safety" ? "shield" : e.kind === "busy" || e.kind === "limit" ? "clock" : "alert", "err-icon"));
    const main = el("div", { class: "err-main" },
      el("div", { class: "err-title", text: e.title }),
      e.text ? el("div", { class: "err-text", text: e.text }) : null);
    const detailBits = [];
    if (e.detail && e.detail !== e.text) detailBits.push(e.detail);
    if (e.status) detailBits.push("HTTP " + e.status + (e.code && !/^http_/.test(e.code) ? " " + e.code : ""));
    if (detailBits.length) main.append(el("div", { class: "err-detail", text: detailBits.join(" · ") }));
    const actions = el("div", { class: "err-actions" });
    if (isBusy(msg) && S.busy.retryTimer) {
      const cd = el("span", { class: "countdown" });
      refs.countdown = cd;
      actions.append(cd,
        el("button", { class: "btn btn-sm", type: "button", text: "Retry now", onclick: () => retryNow(msg) }),
        el("button", { class: "btn btn-sm", type: "button", text: "Cancel", onclick: () => stopGenerating() }));
      setCountdownText(cd, e, gen);
    } else if (last && !S.busy && e.kind !== "input" && e.kind !== "safety") {
      const b = el("button", { class: "btn btn-sm", type: "button", onclick: () => retry(msg) }, icon("retry"), "Try again");
      actions.append(b);
    }
    if (actions.childNodes.length) main.append(actions);
    card.append(main);
    return card;
  }

  function setCountdownText(node, e, gen) {
    const left = Math.max(0, Math.ceil(((e.retryAt || 0) - Date.now()) / 1000));
    node.textContent = "Trying again in " + left + " s (" + gen.autoRetries + " of " + MAX_AUTO_RETRIES + ")";
  }

  function updateCountdown(msg) {
    const refs = nodes.get(msg.id);
    const gen = cur(msg);
    if (refs && refs.countdown && gen.error) setCountdownText(refs.countdown, gen.error, gen);
  }

  function buildMeta(gen) {
    const s = gen.stats;
    if (!s) return null;
    const meta = el("div", { class: "meta" });
    if (s.pool) meta.append(poolBadge(s.pool));
    const parts = [];
    if (s.cached) parts.push("from cache");
    if (s.ttft_ms != null) parts.push(fmtMs(s.ttft_ms) + " to first token");
    if (s.tokens_per_second) parts.push(fmtNum(s.tokens_per_second, 1) + " tok/s");
    if (s.output_tokens != null) {
      parts.push(fmtNum(s.output_tokens) + " tokens" + (s.thinking_tokens ? " (" + fmtNum(s.thinking_tokens) + " thinking)" : ""));
    }
    if (s.queue_ms > 50) parts.push(fmtMs(s.queue_ms) + " in line");
    parts.forEach((p, k) => {
      if (k || s.pool) meta.append(el("span", { class: "sep", text: "·" }));
      meta.append(el("span", { text: p }));
    });
    return meta;
  }

  function buildTrace(gen) {
    const d = el("details", { class: "trace" });
    d.open = !!(gen.ui && gen.ui.traceOpen);
    d.addEventListener("toggle", () => { gen.ui = Object.assign(gen.ui || {}, { traceOpen: d.open }); });
    d.append(el("summary", null, icon("chevR", "chev"), el("span", { text: "Request trace" })));
    const ol = el("ol", { class: "timeline" });
    for (const t of gen.trace) {
      ol.append(el("li", { class: "k-" + t.k + (t.pool ? " " + poolClass(t.pool) : "") },
        el("span", { class: "t", text: fmtRel(t.t) }), el("span", { text: t.text })));
    }
    d.append(ol);
    const id = (gen.stats && gen.stats.request_id) || (gen.error && gen.error.requestId) || gen.requestId;
    if (id) d.append(el("div", { class: "trace-ids", text: "request id " + id }));
    return d;
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      const ta = el("textarea", { readonly: true });
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.append(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      ta.remove();
      return ok;
    }
  }

  async function copyWithFeedback(btn, text) {
    const ok = await copyText(text);
    if (!ok) { toast("Couldn't copy. Select the text and copy it instead."); return; }
    const old = btn.firstChild;
    btn.replaceChildren(icon("check"));
    setTimeout(() => { if (btn.isConnected) btn.replaceChildren(old); }, 1400);
  }

  // ---------------------------------------------------------------- sidebar
  function groupLabel(ts) {
    const d = new Date(ts), today = new Date();
    const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const diff = Math.round((day(today) - day(d)) / 86400000);
    if (diff <= 0) return "Today";
    if (diff === 1) return "Yesterday";
    if (diff < 7) return "Previous 7 days";
    if (diff < 30) return "Previous 30 days";
    return "Older";
  }

  function renderConvList() {
    const q = search.value.trim().toLowerCase();
    const items = S.index.filter((e) => !q || String(e.title || "").toLowerCase().includes(q));
    convList.replaceChildren();
    if (!items.length) {
      convList.append(el("p", { class: "conv-empty", text: q ? "No chats match that search." : "Your chats will show up here." }));
      return;
    }
    let group = null;
    for (const e of items) {
      const g = groupLabel(e.updated || 0);
      if (g !== group) {
        group = g;
        convList.append(el("div", { class: "conv-group", text: g }));
      }
      convList.append(buildConvItem(e));
    }
  }

  function buildConvItem(e) {
    const active = !!(S.conv && S.conv.id === e.id);
    const live = !!(S.busy && S.busy.conv.id === e.id);
    const item = el("div", { class: "conv-item" + (active ? " active" : "") });
    const open = el("button", { class: "conv-open", type: "button", title: e.title || "New chat", "aria-current": active ? "page" : null,
      onclick: () => openConversation(e.id) },
      live ? el("span", { class: "live", title: "Answering" }) : null,
      e.remote ? icon("cloud") : null,
      el("span", { class: "conv-label", text: e.title || "New chat" }));
    const actions = el("div", { class: "conv-actions" },
      iconBtn("edit", "Rename chat", () => startRename(e, item)),
      iconBtn("trash", "Delete chat", () => confirmDelete(e)));
    item.append(open, actions);
    return item;
  }

  function startRename(e, item) {
    const inp = el("input", { class: "conv-rename", "aria-label": "Chat title", maxlength: "80" });
    inp.value = e.title || "";
    item.replaceChildren(inp);
    inp.focus();
    inp.select();
    let finished = false;
    const finish = (save) => {
      if (finished) return;
      finished = true;
      if (save && inp.value.trim()) renameConversation(e.id, inp.value.trim());
      else renderConvList();
    };
    inp.addEventListener("keydown", (k) => {
      if (k.key === "Enter") finish(true);
      else if (k.key === "Escape") { k.preventDefault(); k.stopPropagation(); finish(false); }
    });
    inp.addEventListener("blur", () => finish(true));
  }

  function renameConversation(id, title) {
    const conv = S.conv && S.conv.id === id ? S.conv : loadConv(id);
    if (conv) {
      conv.title = title;
      conv.titleSet = true;
      store.set("conv." + id, conv);
    }
    const entry = S.index.find((x) => x.id === id);
    if (entry) entry.title = title;
    store.set("index", S.index);
    renderConvList();
    if (S.conv && S.conv.id === id) {
      convTitle.textContent = title;
      document.title = title + " · Capstone";
    }
  }

  async function confirmDelete(e) {
    const ok = await confirmBox("Delete this chat?",
      "“" + (e.title || "New chat") + "” will be deleted from this device" + (S.storage ? " and from the server." : "."), "Delete");
    if (ok) deleteConversation(e.id);
  }

  function deleteConversation(id) {
    if (S.busy && S.busy.conv.id === id) stopGenerating();
    store.del("conv." + id);
    S.index = S.index.filter((x) => x.id !== id);
    store.set("index", S.index);
    if (S.conv && S.conv.id === id) newChat();
    else renderConvList();
    fetch(API.conversations + "/" + encodeURIComponent(id) + "?user_id=" + encodeURIComponent(settings.userId), { method: "DELETE" })
      .catch(() => { /* best effort */ });
  }

  async function openConversation(id) {
    if (S.conv && S.conv.id === id) { closeSidebarOnMobile(); return; }
    let conv = S.busy && S.busy.conv.id === id ? S.busy.conv : loadConv(id);
    const entry = S.index.find((x) => x.id === id);
    if (!conv && entry && entry.remote) {
      try {
        const res = await fetch(API.conversations + "/" + encodeURIComponent(id) + "?user_id=" + encodeURIComponent(settings.userId));
        const data = res.ok ? await res.json() : {};
        conv = { id, title: entry.title || "Chat", created: entry.updated, updated: entry.updated, messages: [], titleSet: true };
        for (const m of data.messages || []) {
          if (m.role === "user") conv.messages.push(userMsg(String(m.content || "")));
          else if (m.role === "assistant") {
            const a = assistantMsg();
            Object.assign(cur(a), { content: String(m.content || ""), state: "done" });
            conv.messages.push(a);
          }
        }
        saveConv(conv);
      } catch (err) {
        toast("Couldn't load that chat from the server.");
        return;
      }
    }
    if (!conv) {
      S.index = S.index.filter((x) => x.id !== id);
      store.set("index", S.index);
      renderConvList();
      return;
    }
    S.conv = conv;
    renderThread();
    renderConvList();
    pinToBottom();
    closeSidebarOnMobile();
    input.focus();
  }

  function newChat() {
    S.conv = null;
    renderThread();
    renderConvList();
    closeSidebarOnMobile();
    input.focus();
  }

  async function syncRemote() {
    try {
      const res = await fetch(API.conversations + "?user_id=" + encodeURIComponent(settings.userId), { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      S.storage = !!data.storage;
      if (!data.storage || !Array.isArray(data.conversations)) return;
      let changed = false;
      for (const c of data.conversations) {
        if (typeof c.conversation_id !== "string" || S.index.some((e) => e.id === c.conversation_id)) continue;
        S.index.push({ id: c.conversation_id, title: String(c.title || "Chat").slice(0, 80), updated: (Number(c.updated_at) || 0) * 1000, remote: true });
        changed = true;
      }
      if (changed) {
        S.index.sort((a, b) => b.updated - a.updated);
        store.set("index", S.index);
        renderConvList();
      }
    } catch (e) { /* offline: local chats still work */ }
  }

  // ---------------------------------------------------------- system panel
  let pollTimer = 0;
  function schedulePoll(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, ms);
  }

  async function poll() {
    let st = null;
    try {
      const res = await fetch(API.status, { cache: "no-store" });
      if (res.ok) st = await res.json();
    } catch (e) { st = null; }
    S.statusOk = !!st;
    if (st) {
      S.status = st;
      S.statusAt = Date.now();
    }
    applyStatus(st);
    const open = !panel.hidden;
    schedulePoll(document.hidden ? 60000 : open ? 2000 : 15000);
  }

  function applyStatus(st) {
    if (!st) {
      statusDot.dataset.state = "down";
      modelPill.title = "Can't reach the gateway";
      if (!panel.hidden) renderPanel(null);
      return;
    }
    Object.assign(S.limits, st.limits || {});
    S.storage = !!(st.features && st.features.storage);
    const pools = Array.isArray(st.pools) ? st.pools : [];
    pools.forEach((p, i) => { S.poolInfo[p.name] = { label: p.label || p.name, idx: i }; });
    // "Qwen3.5-2B (Q4_K_M)": the part in brackets is dropped on small screens
    const model = String(st.model || "Qwen3.5-2B");
    const cut = model.indexOf(" (");
    modelName.replaceChildren(cut > 0 ? model.slice(0, cut) : model,
      cut > 0 ? el("span", { class: "model-quant", text: model.slice(cut) }) : "");
    const accepting = pools.filter((p) => p.accepting).length;
    const state = !pools.length ? "unknown" : accepting === pools.length ? "ok" : accepting ? "degraded" : "down";
    statusDot.dataset.state = state;
    modelPill.title = st.model + ": " + (state === "ok" ? "all pools healthy" : state === "degraded" ? "running on fewer pools" : "no pool available");
    renderLengths();
    updateComposer();
    if (!panel.hidden) renderPanel(st);
  }

  function stateInfo(p) {
    if (p.state === "unhealthy") return { text: "Down", cls: "bad" };
    if (p.state === "open") return { text: "Circuit open", cls: "bad" };
    if (p.state === "half_open") return { text: "Testing", cls: "warn" };
    return { text: "Healthy", cls: "ok" };
  }

  function poolCard(p, i) {
    const total = Math.max(1, Number(p.slots_total) || 1);
    const busyRaw = p.upstream_busy != null ? p.upstream_busy : p.busy_here;
    const busy = clamp(Math.round(Number(busyRaw) || 0), 0, total);
    const st = stateInfo(p);
    const card = el("div", { class: "pool-card pool-c" + (i % 3) });
    card.append(el("div", { class: "pool-top" },
      el("span", { class: "pool-name", text: p.label || p.name }),
      el("span", { class: "state " + st.cls, text: st.text })));
    const bar = el("div", { class: "slots", role: "img", "aria-label": busy + " of " + total + " decode slots busy" });
    for (let k = 0; k < total && k < 64; k++) bar.append(el("span", { class: k < busy ? "on" : null }));
    card.append(bar);
    card.append(el("div", { class: "pool-line" },
      el("span", null, el("b", { text: String(busy) }), " of " + total + " slots busy"),
      el("span", null, el("b", { text: String(p.queued_here || 0) }), " waiting")));
    const dl = el("dl", { class: "pool-stats" });
    const row = (k, v) => dl.append(el("dt", { text: k }), el("dd", { text: v }));
    row("Speed, one request alone", fmtNum(p.tokens_per_s_alone, 1) + " tok/s");
    row("Speed each, all slots busy", fmtNum(p.tokens_per_s_at_load, 1) + " tok/s");
    row("Output, last-minute average", fmtNum(p.output_tokens_per_s, 1) + " tok/s");
    row("Answers finished per minute", fmtNum(p.completed_per_min, 0));
    row("Context per slot", fmtNum(p.ctx_per_slot) + " tokens");
    card.append(dl);
    const why = poolDetail(p);
    if (why) card.append(el("p", { class: "pool-detail", text: why }));
    return card;
  }

  /** Why a pool is not taking work, in plain words. */
  function poolDetail(p) {
    if (p.state === "unhealthy") return "Its health check is failing" + (p.detail ? " (" + p.detail + ")" : "") +
      ", so the gateway sends no work there until it passes again.";
    if (p.state === "open") {
      const n = p.breaker_failures || 3;
      const wait = Math.round(Number(p.breaker_retry_in_s) || 0);
      return n + " answers in a row failed, so the circuit breaker stopped sending it work. " +
        (wait > 0 ? "It lets one test request through in " + wait + " s." : "It lets one test request through next.");
    }
    if (p.state === "half_open") return "On probation: the next request tests it. Success closes the circuit; a failure opens it for twice as long.";
    return "";
  }

  function tiles(container, items) {
    container.replaceChildren(...items.map(([value, label, cls]) =>
      el("div", { class: "tile" + (cls ? " " + cls : "") }, el("div", { class: "v", text: value }), el("div", { class: "l", text: label }))));
  }

  function renderPanel(st) {
    panel.classList.toggle("stale", !st);
    const poolCards = $("poolCards");
    if (!st) {
      $("gatewayInfo").textContent = "Not connected";
      poolCards.replaceChildren(el("div", { class: "panel-error", text: "Can't reach the gateway. Trying again every few seconds." }));
      return;
    }
    const g = st.gateway || {};
    $("gatewayInfo").textContent = "Gateway " + (g.id || "?") + (g.count > 1 ? " · 1 of " + g.count + " behind the load balancer" : "") +
      " · up " + fmtDuration(g.uptime_s);
    poolCards.replaceChildren(...(st.pools || []).map(poolCard));

    const lm = st.last_minute || {};
    tiles($("outcomeTiles"), [
      [fmtNum(lm.answered || 0), "Answered", "good"],
      [fmtNum(lm.shed || 0), "Turned away (429)", lm.shed ? "warn" : ""],
      [fmtNum(lm.failed || 0), "Failed (5xx)", lm.failed ? "bad" : "good"],
      [fmtNum(lm.cancelled || 0), "Stopped by the user", ""],
    ]);
    const kinds = ["answered", "shed", "rejected", "cancelled", "failed"];
    const total = kinds.reduce((a, k) => a + (lm[k] || 0), 0);
    const bar = $("outcomeBar");
    bar.replaceChildren(...kinds.filter((k) => lm[k]).map((k) => {
      const s = el("span", { class: "s-" + k, title: k + ": " + lm[k] });
      s.style.width = ((lm[k] / total) * 100).toFixed(2) + "%";
      return s;
    }));

    const r = st.recent || {};
    tiles($("latencyTiles"), [
      [fmtS(r.ttft_p50_s), "First token, median"],
      [fmtS(r.ttft_p95_s), "First token, p95"],
      [fmtS(r.queue_p95_s), "Wait for a slot, p95"],
      [fmtS(r.total_p95_s), "Whole answer, p95"],
    ]);

    const pools = st.pools || [];
    const rps = pools.reduce((a, p) => a + (Number(p.max_rps) || 0), 0);
    const slots = pools.reduce((a, p) => a + (Number(p.slots_total) || 0), 0);
    $("capacityText").replaceChildren(
      el("b", { text: fmtNum(slots) }), " decode slots can finish about ",
      el("b", { text: fmtNum(rps * 60, rps * 60 < 10 ? 1 : 0) }), " answers a minute (200 tokens each, all slots busy). Beyond that the gateway turns requests away with 429 instead of letting them time out.",
      el("span", { class: "formula", text: "max rate = Σ slots ÷ seconds per answer at load" }));
    updatedAgo();
  }

  function updatedAgo() {
    const node = $("updatedAgo");
    if (!S.statusAt) { node.textContent = ""; return; }
    const s = Math.round((Date.now() - S.statusAt) / 1000);
    node.textContent = s < 2 ? "updated just now" : "updated " + s + " s ago";
  }

  function setPanel(open) {
    panel.hidden = !open;
    settings.panel = open;
    saveSettings();
    const t = $("panelToggle");
    t.setAttribute("aria-pressed", String(open));
    t.setAttribute("aria-label", open ? "Hide system panel" : "Show system panel");
    if (open) {
      renderPanel(S.statusOk === false ? null : S.status);
      schedulePoll(0);
    }
  }

  // --------------------------------------------------------------- composer
  function autosize(ta, max) {
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight + 2, max || 260) + "px";
  }

  let lastBusyState = null;
  function updateComposer() {
    const busy = !!S.busy;
    const len = input.value.length;
    const max = S.limits.max_message_chars;
    const over = len > max;
    if (busy !== lastBusyState) {
      lastBusyState = busy;
      sendBtn.replaceChildren(icon(busy ? "stop" : "arrowUp"));
      sendBtn.classList.toggle("stop", busy);
      sendBtn.setAttribute("aria-label", busy ? "Stop the answer" : "Send message");
      sendBtn.title = busy ? "Stop (Esc)" : "Send (Enter)";
    }
    sendBtn.disabled = busy ? false : !input.value.trim() || over;
    counter.textContent = len > max * 0.8 ? fmtNum(len) + " / " + fmtNum(max) : "";
    counter.classList.toggle("over", over);
    composerBox.classList.toggle("over", over);
    const elsewhere = busy && (!S.conv || S.conv.id !== S.busy.conv.id);
    busyNote.hidden = !elsewhere;
    if (elsewhere) {
      busyNote.replaceChildren("Still answering in “" + S.busy.conv.title + "”. ",
        el("button", { class: "link-btn", type: "button", text: "Open it", onclick: () => openConversation(S.busy.conv.id) }),
        el("button", { class: "link-btn", type: "button", text: "Stop it", onclick: () => stopGenerating() }));
    }
  }

  function renderLengths() {
    const seg = $("lengthSeg");
    const cap = S.limits.max_tokens_cap;
    const options = LENGTHS.map(([label, t]) => [label, Math.min(t, cap)]).filter((o, i, a) => i === 0 || o[1] > a[i - 1][1]);
    if (!options.some((o) => o[1] === settings.maxTokens)) {
      const closest = options.reduce((a, o) => (Math.abs(o[1] - settings.maxTokens) < Math.abs(a[1] - settings.maxTokens) ? o : a));
      settings.maxTokens = closest[1];
    }
    const key = options.map((o) => o.join(":")).join(",") + "|" + settings.maxTokens;
    if (seg.dataset.key === key) return;
    seg.dataset.key = key;
    seg.replaceChildren(...options.map(([label, t]) => {
      const b = el("button", { type: "button", role: "radio", "aria-checked": String(t === settings.maxTokens), title: "Up to " + t + " tokens", text: label });
      b.addEventListener("click", () => { settings.maxTokens = t; saveSettings(); renderLengths(); });
      return b;
    }));
  }

  function renderThinking() {
    $("thinkingChip").setAttribute("aria-pressed", String(!!settings.thinking));
  }

  // ------------------------------------------------------------- scrolling
  let pinned = true;
  function pinToBottom() {
    pinned = true;
    scroller.scrollTop = scroller.scrollHeight;
    jump.hidden = true;
  }
  function maybeAutoScroll() {
    if (pinned) scroller.scrollTop = scroller.scrollHeight;
  }

  // ------------------------------------------------------------- dialogs
  const anyDialogOpen = () => !!document.querySelector("dialog[open]");

  function confirmBox(title, text, yesLabel) {
    const dlg = $("confirmDialog"), yes = $("confirmYes"), no = $("confirmNo");
    $("confirmTitle").textContent = title;
    $("confirmText").textContent = text;
    yes.textContent = yesLabel || "Delete";
    return new Promise((resolve) => {
      const done = (v) => {
        yes.removeEventListener("click", onYes);
        no.removeEventListener("click", onNo);
        dlg.removeEventListener("cancel", onCancel);
        if (dlg.open) dlg.close();
        resolve(v);
      };
      const onYes = () => done(true);
      const onNo = () => done(false);
      const onCancel = (ev) => { ev.preventDefault(); done(false); };
      yes.addEventListener("click", onYes);
      no.addEventListener("click", onNo);
      dlg.addEventListener("cancel", onCancel);
      dlg.showModal();
      no.focus();
    });
  }

  function openSettings() {
    $("userIdInput").value = settings.userId;
    $("tempInput").value = String(settings.temperature);
    $("tempOut").textContent = Number(settings.temperature).toFixed(1);
    syncSeg($("themeSeg"), settings.theme);
    syncSeg($("fontSeg"), settings.font);
    $("settingsDialog").showModal();
  }

  function syncSeg(seg, value) {
    seg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.value === value)));
  }

  function applyTheme() {
    const root = document.documentElement;
    if (settings.theme === "light" || settings.theme === "dark") root.setAttribute("data-theme", settings.theme);
    else root.removeAttribute("data-theme");
    root.setAttribute("data-font", settings.font === "sans" ? "sans" : "serif");
  }

  function setUserId(id) {
    id = String(id || "").trim();
    if (!ID_RE.test(id)) {
      toast("An ID can use letters, digits and . _ @ - (up to 64).");
      $("userIdInput").value = settings.userId;
      return;
    }
    if (id === settings.userId) return;
    settings.userId = id;
    saveSettings();
    $("whoami").textContent = "ID " + id;
    S.index = S.index.filter((e) => !e.remote);       // the old ID's server chats
    store.set("index", S.index);
    renderConvList();
    syncRemote();
    toast("Now using the ID “" + id + "”.");
  }

  async function openMemory() {
    const dlg = $("memoryDialog"), text = $("memoryText"), status = $("memoryStatus"), save = $("memorySave");
    text.value = "";
    status.textContent = "Loading…";
    save.disabled = true;
    dlg.showModal();
    try {
      const res = await fetch(API.memory + "?user_id=" + encodeURIComponent(settings.userId), { cache: "no-store" });
      const data = await res.json();
      text.value = data.notes || "";
      S.storage = !!data.storage;
      status.textContent = data.storage ? "Saved for the ID “" + settings.userId + "”." :
        "Server storage (DynamoDB) is off in this environment, so memory can't be saved here.";
      save.disabled = !data.storage;
    } catch (e) {
      status.textContent = "Couldn't load memory: the gateway is not reachable.";
    }
  }

  async function saveMemory() {
    const save = $("memorySave");
    save.disabled = true;
    try {
      const res = await fetch(API.memory, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: settings.userId, notes: $("memoryText").value.slice(0, 2000) }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.saved) {
        $("memoryDialog").close();
        toast("Memory saved. It applies to your next messages.");
      } else {
        $("memoryStatus").textContent = "Couldn't save memory right now.";
      }
    } catch (e) {
      $("memoryStatus").textContent = "Couldn't save memory: the gateway is not reachable.";
    } finally {
      save.disabled = false;
    }
  }

  async function clearAll() {
    const ok = await confirmBox("Delete all chats on this device?",
      "Every chat stored in this browser will be deleted. Copies on the server are not affected.", "Delete all");
    if (!ok) return;
    if (S.busy) stopGenerating();
    for (const e of S.index) store.del("conv." + e.id);
    S.index = [];
    store.set("index", S.index);
    $("settingsDialog").close();
    newChat();
    toast("All chats on this device were deleted.");
  }

  // ------------------------------------------------------------- utilities
  function announce(text) {
    announcer.textContent = "";
    setTimeout(() => { announcer.textContent = text; }, 40);
  }

  let toastTimer = 0;
  function toast(text) {
    toastEl.textContent = text;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 3400);
  }

  const isMobile = () => window.matchMedia("(max-width: 820px)").matches;

  function toggleSidebar(show) {
    if (isMobile()) {
      const open = show != null ? show : !app.classList.contains("sidebar-open");
      app.classList.toggle("sidebar-open", open);
      $("scrim").hidden = !open;
      return;
    }
    const visible = show != null ? show : app.classList.contains("no-sidebar");
    app.classList.toggle("no-sidebar", !visible);
    settings.sidebar = visible;
    saveSettings();
  }

  function closeSidebarOnMobile() {
    if (isMobile()) toggleSidebar(false);
  }

  function greet() {
    const h = new Date().getHours();
    return h < 5 ? "Burning the midnight oil?" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : h < 22 ? "Good evening" : "Good evening";
  }

  function tick() {
    if (S.busy) {
      const gen = cur(S.busy.msg);
      const refs = nodes.get(S.busy.msg.id);
      if (gen.state === "queued" && refs && refs.statusMeta && gen.queue) {
        refs.statusMeta.textContent = queueMeta(gen.queue);
        updateQueueProgress(gen, refs);
      }
    }
    if (!panel.hidden) updatedAgo();
  }

  // ------------------------------------------------------------------ wiring
  function wire() {
    $("composer").addEventListener("submit", (e) => {
      e.preventDefault();
      if (S.busy) stopGenerating();
      else send(input.value);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.altKey && !e.isComposing) {
        e.preventDefault();
        if (!S.busy) send(input.value);
      }
    });
    input.addEventListener("input", () => { autosize(input); updateComposer(); });

    $("thinkingChip").addEventListener("click", () => {
      settings.thinking = !settings.thinking;
      saveSettings();
      renderThinking();
      toast(settings.thinking ? "Thinking on: the model reasons first, so answers start later." : "Thinking off.");
    });

    $("suggestions").addEventListener("click", (e) => {
      const b = e.target.closest(".suggestion");
      if (b) send(b.dataset.prompt);
    });

    thread.addEventListener("click", (e) => {
      const b = e.target.closest("[data-copy-code]");
      if (!b) return;
      const code = b.closest(".codeblock").querySelector("code");
      copyText(code ? code.textContent : "").then((ok) => {
        b.textContent = ok ? "Copied" : "Copy failed";
        setTimeout(() => { if (b.isConnected) b.textContent = "Copy"; }, 1400);
      });
    });

    scroller.addEventListener("scroll", () => {
      pinned = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
      jump.hidden = pinned || thread.hidden;
    }, { passive: true });
    jump.addEventListener("click", pinToBottom);

    $("newChat").addEventListener("click", newChat);
    search.addEventListener("input", renderConvList);
    $("sidebarCollapse").addEventListener("click", () => toggleSidebar(false));
    $("sidebarOpen").addEventListener("click", () => toggleSidebar(true));
    $("scrim").addEventListener("click", () => toggleSidebar(false));

    $("panelToggle").addEventListener("click", () => setPanel(panel.hidden));
    $("panelClose").addEventListener("click", () => setPanel(false));
    modelPill.addEventListener("click", () => setPanel(true));

    $("openSettings").addEventListener("click", openSettings);
    $("openMemory").addEventListener("click", openMemory);
    $("memorySave").addEventListener("click", saveMemory);
    $("newIdBtn").addEventListener("click", () => { const id = newUserId(); $("userIdInput").value = id; setUserId(id); });
    $("userIdInput").addEventListener("change", (e) => setUserId(e.target.value));
    $("userIdInput").addEventListener("keydown", (e) => { if (e.key === "Enter") setUserId(e.target.value); });
    $("tempInput").addEventListener("input", (e) => {
      settings.temperature = clamp(parseFloat(e.target.value) || 0, 0, 2);
      $("tempOut").textContent = settings.temperature.toFixed(1);
      saveSettings();
    });
    $("themeSeg").addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      settings.theme = b.dataset.value;
      saveSettings();
      applyTheme();
      syncSeg($("themeSeg"), settings.theme);
    });
    $("fontSeg").addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      settings.font = b.dataset.value;
      saveSettings();
      applyTheme();
      syncSeg($("fontSeg"), settings.font);
    });
    $("clearAllBtn").addEventListener("click", clearAll);
    document.querySelectorAll("dialog").forEach((dlg) => {
      dlg.addEventListener("click", (e) => {
        if (e.target === dlg && dlg.id !== "confirmDialog") dlg.close();   // backdrop click
        const c = e.target.closest("[data-close]");
        if (c) dlg.close();
      });
    });

    document.addEventListener("keydown", (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (e.key === "Escape" && S.busy && !anyDialogOpen() && !e.defaultPrevented) {
        e.preventDefault();
        stopGenerating();
        return;
      }
      if (mod && !e.shiftKey && (e.key === "k" || e.key === "K")) {
        e.preventDefault();
        if (anyDialogOpen()) return;
        newChat();
        return;
      }
      if (mod && e.key === "/") {
        e.preventDefault();
        setPanel(panel.hidden);
        return;
      }
      // Typing anywhere goes to the message box.
      if (!mod && !e.altKey && e.key.length === 1 && document.activeElement === document.body && !anyDialogOpen()) {
        input.focus();
      }
    });

    document.addEventListener("visibilitychange", () => { if (!document.hidden) schedulePoll(0); });
    window.addEventListener("pagehide", () => { if (S.conv && S.conv.messages.length) store.set("conv." + S.conv.id, S.conv); });
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
  }

  function init() {
    document.querySelectorAll("[data-icon]").forEach((n) => {
      n.innerHTML = svg(n.dataset.icon);
      n.setAttribute("aria-hidden", "true");
    });
    applyTheme();
    $("greeting").textContent = greet();
    $("whoami").textContent = "ID " + settings.userId;
    if (!settings.sidebar && !isMobile()) app.classList.add("no-sidebar");
    renderLengths();
    renderThinking();
    renderConvList();
    renderThread();
    updateComposer();
    wire();
    if (settings.panel && window.innerWidth > 1180) setPanel(true);
    poll();
    syncRemote();
    setInterval(tick, 1000);
    input.focus();
  }

  init();
})();
