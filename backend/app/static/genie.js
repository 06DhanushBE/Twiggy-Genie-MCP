// Genie chat: streaming replies with a tool-call trace (G1), live cart panel, live order tracking (G3), voice.
const csrf = document.querySelector('meta[name="csrf"]').content;
const $ = (id) => document.getElementById(id);
const log = $("log"),
  input = $("input"),
  sendBtn = $("send");
const STEPS = [
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
];
const STATUS_SVG = {
  PLACED: "receipt",
  ACCEPTED: "checklist",
  PREPARING: "chef-hat",
  OUT_FOR_DELIVERY: "delivery-bike",
  DELIVERED: "food-package",
  CANCELLED: "plate",
};
function statusIcon(status, size = "") {
  const px = size === "small" ? 24 : 34;
  return `<img class="sicon ${size} ${status === "CANCELLED" ? "cancelled" : ""}" width="${px}" height="${px}" alt="" src="/static/svg/${STATUS_SVG[status] || "receipt"}.svg">`;
}
const empty = (svg, text) =>
  `<div class="empty"><img width="84" height="84" src="/static/svg/${svg}.svg" alt=""><p class="muted">${text}</p></div>`;
// The open chat is remembered in localStorage; its messages live in Supabase. null = a new chat not saved yet.
let thread = localStorage.getItem("genie_thread");
let busy = false;
const esc = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const rs = (n) => "Rs " + Number(n).toLocaleString("en-IN");

// Tiny, safe markdown: escape first, then **bold** and "- " lists.
function md(text) {
  const out = [];
  let list = false;
  for (const raw of esc(text).split("\n")) {
    const line = raw.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
    const item = line.match(/^\s*(?:[-*•]|\d+\.)\s+(.*)/);
    if (item) {
      if (!list) {
        out.push("<ul>");
        list = true;
      }
      out.push(`<li>${item[1]}</li>`);
      continue;
    }
    if (list) {
      out.push("</ul>");
      list = false;
    }
    out.push(line.trim() ? line + "<br>" : "<br>");
  }
  if (list) out.push("</ul>");
  return out.join("").replace(/(<br>)+$/, "");
}

function add(role, html) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + role;
  wrap.innerHTML = html;
  log.appendChild(wrap);
  log.scrollTop = log.scrollHeight;
  return wrap;
}

function toolRow(t) {
  const d = document.createElement("details");
  d.className = "tool" + (t.ok ? "" : " err");
  d.innerHTML =
    `<summary>${t.ok ? "✓" : "✗"} <span class="name">${esc(t.name)}</span>` +
    `<span class="muted">${esc(t.summary || "")}</span></summary>` +
    `<pre>args: ${esc(JSON.stringify(t.args, null, 1))}\n\nresult: ${esc(JSON.stringify(t.result, null, 1))}</pre>`;
  return d;
}

function addStatus(status, orderId, message) {
  add(
    "status",
    `<div class="status-card">${statusIcon(status)} <span>Order #${orderId}: ${esc(message)}</span></div>`,
  );
}

// ---------- chat history ----------
function setThread(id) {
  thread = id;
  id
    ? localStorage.setItem("genie_thread", id)
    : localStorage.removeItem("genie_thread");
  document
    .querySelectorAll(".thread")
    .forEach((d) => d.classList.toggle("active", d.dataset.id === id));
}

function clearLog() {
  log.querySelectorAll(".msg:not(#welcome)").forEach((m) => m.remove());
}

async function loadThreads() {
  const { threads } = await api("GET", "/genie/api/threads");
  const el = $("threads");
  el.innerHTML = threads.length
    ? threads
        .map(
          (t) =>
            `<div class="thread ${t.id === thread ? "active" : ""}" data-id="${esc(t.id)}" title="${esc(t.title)}">
       <span>${esc(t.title)}</span><button class="link del" data-del="${esc(t.id)}" title="Delete chat">×</button></div>`,
        )
        .join("")
    : `<p class="muted">No chats yet.</p>`;
  el.querySelectorAll(".thread").forEach(
    (d) => (d.onclick = () => openThread(d.dataset.id)),
  );
  el.querySelectorAll("[data-del]").forEach(
    (b) =>
      (b.onclick = async (e) => {
        e.stopPropagation();
        if (!confirm("Delete this chat?")) return;
        await api("DELETE", `/genie/api/threads/${b.dataset.del}`);
        if (b.dataset.del === thread) newChat();
        loadThreads();
      }),
  );
  return threads;
}

async function openThread(id) {
  if (busy) return;
  if (room && id !== thread) stopVoice();
  let data;
  try {
    data = await api("GET", `/genie/api/threads/${id}`);
  } catch {
    newChat();
    return;
  }
  setThread(id);
  clearLog();
  $("welcome").hidden = data.items.length > 0;
  for (const it of data.items) {
    if (it.kind === "user")
      add("user", `<div class="bubble">${esc(it.content)}</div>`);
    else if (it.kind === "assistant") {
      const m = add(
        "bot",
        `<div class="trace"></div><div class="bubble">${md(it.content) || "<span class='muted'>(no reply)</span>"}</div>`,
      );
      (it.trace || []).forEach((t) =>
        m.querySelector(".trace").appendChild(toolRow(t)),
      );
    } else if (it.kind === "status")
      addStatus(it.status, it.order_id, it.content);
  }
  log.scrollTop = log.scrollHeight;
  data.awaiting_confirmation ? quick(["Yes", "No, change something"]) : chips();
}

function newChat() {
  if (busy) return;
  if (room) stopVoice();
  setThread(null);
  clearLog();
  $("welcome").hidden = false;
  chips();
  input.focus();
}

function argText(args) {
  const parts = Object.entries(args || {})
    .filter(
      ([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length),
    )
    .map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join("/") : v}`);
  return parts.join(", ");
}

// ---------- one turn in the log (shared by typed chat and voice) ----------
function startTurn(userText) {
  $("welcome").hidden = true;
  add("user", `<div class="bubble">${esc(userText)}</div>`);
  const bot = add(
    "bot",
    `<div class="trace"></div><div class="bubble typing"></div>`,
  );
  return {
    trace: bot.querySelector(".trace"),
    bubble: bot.querySelector(".bubble"),
    rows: {},
    reply: "",
  };
}

function onEvent(t, ev) {
  if (ev.type === "thread") {
    if (ev.thread_id !== thread) setThread(ev.thread_id);
  } else if (ev.type === "token") {
    t.reply += ev.text;
    t.bubble.innerHTML = md(t.reply);
  } else if (ev.type === "tool_start") {
    const d = document.createElement("details");
    d.className = "tool";
    d.innerHTML = `<summary>⏳ <span class="name">${esc(ev.name)}</span><span class="muted">${esc(argText(ev.args))}</span></summary>`;
    t.trace.appendChild(d);
    t.rows[ev.id] = d;
  } else if (ev.type === "tool_end") {
    const d = t.rows[ev.id];
    if (!d) return;
    const done = toolRow(ev);
    d.replaceWith(done);
    t.rows[ev.id] = done;
  } else if (ev.type === "cart") renderCart(ev.cart);
  else if (ev.type === "preview") renderCart({ ...ev.preview, preview: true });
  else if (ev.type === "order") {
    renderCart(null);
    loadOrders();
  } else if (ev.type === "error") {
    t.reply += "\n" + ev.message;
    t.bubble.innerHTML = md(t.reply);
  }
  log.scrollTop = log.scrollHeight;
}

function endTurn(t) {
  t.bubble.classList.remove("typing");
  if (!t.reply) t.bubble.innerHTML = "<span class='muted'>(no reply)</span>";
  loadThreads().catch(() => {});
  if (/place the order\?|\(yes\/no\)|confirm/i.test(t.reply))
    quick(["Yes", "No, change something"]);
  else chips();
}

async function send(text) {
  text = text.trim();
  if (!text || busy) return;
  busy = true;
  sendBtn.disabled = true;
  input.value = "";
  const turn = startTurn(text);
  let finished = false;
  try {
    const res = await fetch("/genie/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF": csrf },
      body: JSON.stringify({ thread_id: thread, message: text }),
    });
    if (res.status === 401) {
      location.href = "/login?next=/genie";
      return;
    }
    if (res.status === 404) {
      setThread(null);
      throw new Error("that chat no longer exists, start a new one");
    }
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "HTTP " + res.status);
    }
    const reader = res.body.getReader(),
      decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const data = chunk
          .split("\n")
          .filter((l) => l.startsWith("data: "))
          .map((l) => l.slice(6))
          .join("\n");
        if (!data) continue;
        const ev = JSON.parse(data);
        if (ev.type === "done") finished = true;
        onEvent(turn, ev);
      }
    }
  } catch (e) {
    if (!thread) {
      turn.reply += "\nConnection problem: " + e.message;
      turn.bubble.innerHTML = md(turn.reply);
    }
  } finally {
    busy = false;
    sendBtn.disabled = false;
    input.focus();
    endTurn(turn);
  }
  // The host ends web requests after 150 s, but Genie keeps working and saves its reply. If the stream stopped
  // before the end, wait for the saved reply and redraw the chat from history.
  if (!finished && thread) await waitForSavedReply(thread);
}

async function waitForSavedReply(id) {
  voiceState("Still working…");
  for (let i = 0; i < 100; i++) {
    await new Promise((r) => setTimeout(r, 3000));
    if (id !== thread) break; // user switched chats
    try {
      const data = await api("GET", `/genie/api/threads/${id}`);
      if (!data.busy) {
        await openThread(id);
        break;
      }
    } catch {
      /* keep waiting */
    }
  }
  voiceState("");
  api("GET", "/api/cart")
    .then(renderCart)
    .catch(() => {});
  loadOrders();
}

// ---------- cart panel ----------
async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json", "X-CSRF": csrf },
    body: body && JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || data.detail || res.status);
  return data;
}

function renderCart(cart) {
  const el = $("cart");
  if (!cart || !cart.items || !cart.items.length) {
    el.innerHTML = empty("take-away", "Empty. Ask Genie for something tasty.");
    return;
  }
  const head = cart.preview
    ? `<p><span class="pill yellow">Preview</span> ${esc(cart.restaurant_name)} · ETA ${cart.eta_minutes} min<br><span class="muted">Deliver to ${esc(cart.deliver_to)}</span></p>`
    : `<p><b>${esc(cart.restaurant_name || "")}</b>${cart.eta_minutes ? ` · ETA ${cart.eta_minutes} min` : ""}</p>`;
  const lines = cart.items
    .map(
      (x) => `<div class="line"><div>${esc(x.name)}<br>
      <span class="muted">${rs(x.unit_price)} each</span>${x.problem ? `<br><span class="bad">${esc(x.problem)}</span>` : ""}</div>
      <div class="qty"><button data-dish="${esc(x.dish_id)}" data-q="${x.quantity - 1}">−</button>${x.quantity}
      <button data-dish="${esc(x.dish_id)}" data-q="${x.quantity + 1}">+</button></div></div>`,
    )
    .join("");
  const warns =
    (cart.warnings || [])
      .map((w) => `<div class="warn">⚠ ${esc(w)}</div>`)
      .join("") +
    (cart.preview
      ? `<div class="warn">Waiting for your "yes" in the chat.</div>`
      : "");
  el.innerHTML =
    head +
    lines +
    `<div class="total"><span>Total</span><span>${rs(cart.total)}</span></div>` +
    warns +
    `<button class="secondary small" id="clearCart" style="margin-top:10px">Clear cart</button>`;
  el.querySelectorAll("button[data-dish]").forEach(
    (b) =>
      (b.onclick = async () => {
        try {
          renderCart(
            await api("PUT", `/api/cart/items/${b.dataset.dish}`, {
              quantity: +b.dataset.q,
            }),
          );
        } catch (e) {
          alert(e.message);
        }
      }),
  );
  $("clearCart").onclick = async () =>
    renderCart(await api("DELETE", "/api/cart"));
}

// ---------- orders panel + live tracking (G3) ----------
async function loadOrders() {
  const el = $("orders");
  try {
    const { orders } = await api("GET", "/api/orders?limit=4");
    if (!orders.length) {
      el.innerHTML = empty(
        "delivery-time",
        "No orders yet. They show up here live.",
      );
      return;
    }
    el.innerHTML = orders
      .map((o) => {
        const step = STEPS.indexOf(o.status);
        const bars = STEPS.map(
          (_, i) =>
            `<span class="${i <= step || o.status === "CANCELLED" ? "on" : ""}"></span>`,
        ).join("");
        return `<div class="order ${o.status === "CANCELLED" ? "cancelled" : ""}">
        <b>#${o.order_id}</b> ${esc(o.restaurant_name)} · ${rs(o.total)}
        <div class="steps">${bars}</div>
        <span class="muted status-line">${statusIcon(o.status, "small")} ${o.status.replaceAll("_", " ")}${o.minutes_left ? ` · ${o.minutes_left} min left` : ""}</span>
        ${o.can_cancel ? `<button class="link" data-cancel="${o.order_id}" style="margin-left:8px">Cancel</button>` : ""}</div>`;
      })
      .join("");
    el.querySelectorAll("button[data-cancel]").forEach(
      (b) =>
        (b.onclick = async () => {
          if (!confirm("Cancel order #" + b.dataset.cancel + "?")) return;
          try {
            await api("POST", `/api/orders/${b.dataset.cancel}/cancel`);
            loadOrders();
          } catch (e) {
            alert(e.message);
          }
        }),
    );
  } catch {
    el.innerHTML = `<p class="muted">Couldn't load orders.</p>`;
  }
}

function listen() {
  const es = new EventSource("/genie/api/events");
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type !== "order_event") return;
    addStatus(ev.status, ev.order_id, ev.message);
    loadOrders();
  };
}

// ---------- suggestions (time of day), voice ----------
// Suggestion chips: plain strings, or [text, svg name] pairs.
function quick(list) {
  $("chips").innerHTML = list
    .map((x) => {
      const [t, icon] = Array.isArray(x) ? x : [x, null];
      return `<button type="button" data-say="${esc(t)}">${icon ? `<img width="18" height="18" src="/static/svg/${icon}.svg" alt="">` : ""}${esc(t)}</button>`;
    })
    .join("");
  $("chips")
    .querySelectorAll("button")
    .forEach((b) => (b.onclick = () => send(b.dataset.say)));
}
function chips() {
  if (!$("welcome").hidden) {
    $("chips").innerHTML = "";
    return;
  } // the welcome cards already offer ideas
  const h = new Date().getHours();
  const meal =
    h < 11
      ? ["A quick South Indian breakfast", "coffee"]
      : h < 16
        ? ["A light lunch under 300", "noodles"]
        : h < 19
          ? ["Something spicy to snack on", "hot-sauce"]
          : h < 23
            ? ["Biryani for two", "take-away"]
            : ["A late-night dessert", "cake"];
  quick([
    meal,
    ["What's my usual?", "receipt"],
    ["Track my order", "delivery-bike"],
    ["Kuch spicy chahiye, 30 min mein", "chinese-food"],
  ]);
}
document
  .querySelectorAll("#welcome [data-say]")
  .forEach((b) => (b.onclick = () => send(b.dataset.say)));

// ---------- real-time voice (LiveKit): mic in, Genie's voice out ----------
let room = null,
  voiceTurn = null;
const STATE_TEXT = {
  initializing: "Connecting…",
  listening: "Listening…",
  thinking: "Thinking…",
  speaking: "Speaking…",
};

function setMic(live) {
  $("mic").classList.toggle("live", live);
  $("mic").title = live
    ? "Stop talking to Genie"
    : "Talk to Genie (real-time voice)";
}
function voiceState(text) {
  const el = $("voiceState");
  el.hidden = !text;
  el.textContent = text || "";
}

// Each voice event carries its turn id, so replies land in the right bubble even if the user talks again
// before the previous answer has finished. When a turn ends, the chat is redrawn from the saved history,
// so the final reply always shows even if a live update was missed.
const voiceTurns = {};
function onVoiceEvent(ev) {
  const id = ev.turn || 0;
  if (ev.type === "user_text") {
    voiceTurns[id] = startTurn(ev.text);
    return;
  }
  const t = voiceTurns[id];
  if (!t) return;
  if (ev.type === "done") {
    endTurn(t);
    delete voiceTurns[id];
    if (!Object.keys(voiceTurns).length && thread)
      setTimeout(() => openThread(thread), 400);
  } else onEvent(t, ev);
}

async function startVoice() {
  if (!window.LivekitClient) {
    alert("Voice library failed to load. Check your connection.");
    return;
  }
  const LK = window.LivekitClient;
  setMic(true);
  voiceState("Connecting…");
  try {
    const cfg = await api("POST", "/genie/api/voice/token", {
      thread_id: thread,
    });
    if (cfg.thread_id !== thread) {
      setThread(cfg.thread_id);
      clearLog();
    }
    room = new LK.Room({ adaptiveStream: true, dynacast: true });
    room.on(LK.RoomEvent.TrackSubscribed, (track) => {
      if (track.kind === "audio") {
        const el = track.attach();
        el.dataset.genie = "1";
        document.body.appendChild(el);
      }
    });
    room.on(LK.RoomEvent.DataReceived, (payload, _p, _k, topic) => {
      if (topic === "genie")
        onVoiceEvent(JSON.parse(new TextDecoder().decode(payload)));
    });
    room.on(LK.RoomEvent.ParticipantAttributesChanged, (changed) => {
      const s = changed["lk.agent.state"];
      if (s) voiceState(STATE_TEXT[s] || s);
    });
    room.on(LK.RoomEvent.Disconnected, stopVoiceUI);
    await room.connect(cfg.url, cfg.token);
    await room.localParticipant.setMicrophoneEnabled(true);
    voiceState("Waiting for Genie…");
    loadThreads().catch(() => {});
  } catch (e) {
    alert("Couldn't start voice: " + e.message);
    stopVoice();
  }
}

function stopVoiceUI() {
  setMic(false);
  voiceState("");
  document.querySelectorAll("audio[data-genie]").forEach((el) => el.remove());
  Object.keys(voiceTurns).forEach((k) => { endTurn(voiceTurns[k]); delete voiceTurns[k]; });
  room = null;
  if (thread) waitForSavedReply(thread);   // an answer still running on the server is shown once it's saved
}
function stopVoice() {
  if (room) room.disconnect();
  stopVoiceUI();
}

$("mic").onclick = () => (room ? stopVoice() : startVoice());
window.addEventListener("beforeunload", () => room && room.disconnect());
$("newChat").onclick = newChat;
$("composer").onsubmit = (e) => {
  e.preventDefault();
  send(input.value);
};

api("GET", "/api/cart")
  .then(renderCart)
  .catch(() => renderCart(null));
loadOrders();
listen();
// Reopen the last chat (or the most recent one) after a reload.
loadThreads()
  .then((list) => {
    const last = list.find((t) => t.id === thread) || list[0];
    last ? openThread(last.id) : newChat();
  })
  .catch(() => newChat());
