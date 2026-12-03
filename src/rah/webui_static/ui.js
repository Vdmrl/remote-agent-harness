"use strict";

const byId = id => document.getElementById(id);
const apiKey = document.querySelector('meta[name="rah-ui"]').content;
const settings = { connected: false, session_id: null, tunnel: "unmounted", run_id: null };
let cursor = 0;
let streamController;
let streamVersion = 0;
let retryTimer;
let retryDelay = 350;
let pendingResult;
let acting = false;
let chosenFolder;
let directoryVersion = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, body) {
  const response = await fetch("/local/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-RAH-UI": apiKey, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "The request failed. Check the connection.");
  }
  return response.json();
}

function flash(message) {
  const notice = byId("notice");
  notice.textContent = message || "";
  notice.hidden = !message;
}

function setSignal(id, label, state = "") {
  const node = byId(id);
  if (node.textContent !== label) node.textContent = label;
  node.dataset.state = state;
}

function render() {
  const { connected, session_id, tunnel, mount_mode, run_id, outcome } = settings;
  const busy = Boolean(run_id);
  setSignal("connection-state", connected ? "Connected" : "Disconnected", connected ? "active" : "");
  byId("session-id").textContent = session_id || "—";
  byId("connection-action").textContent = connected ? "Disconnect" : "Connect";
  byId("connection-action").disabled = acting;
  setSignal("tunnel-state", tunnel === "active" ? "Tunnel active · " + mount_mode :
    tunnel === "closed" ? "Tunnel disconnected" : "Tunnel inactive", tunnel);
  setSignal("run-state", outcome || "Ready", outcome || "");
  byId("server").readOnly = byId("token").readOnly = connected;
  byId("account-form").hidden = connected;
  byId("logout").hidden = !connected || !settings.username;
  byId("logout").disabled = acting;
  byId("mount").disabled = !connected || acting || busy || !byId("folder").value.trim();
  byId("unmount").disabled = acting || busy || !mount_mode;
  byId("mount-modes").disabled = busy || acting;
  byId("send").disabled = !connected || busy || acting || tunnel === "closed";
  byId("cancel").disabled = !busy || acting;
  byId("reconnect").disabled = !session_id;
  byId("chat-empty").textContent = connected ? "Send a message to start a run." : "Connect to a server to send a message.";
}

function stopStream() {
  clearTimeout(retryTimer);
  streamController?.abort();
  streamVersion += 1;
  setSignal("stream-state", "Stream idle");
}

function adopt(state) {
  if (state.session_id !== settings.session_id) {
    stopStream();
    cursor = 0;
    pendingResult = null;
    byId("events").replaceChildren(byId("events-empty"));
    byId("events-empty").hidden = false;
  }
  Object.assign(settings, state);
  render();
}

async function action(fn) {
  if (acting) return;
  acting = true;
  render();
  flash();
  try {
    await fn();
  } catch (error) {
    flash(error.message);
    try { adopt(await api("state")); } catch { /* Keep the last known state. */ }
  } finally {
    acting = false;
    render();
  }
}

function addMessage(role, text) {
  const article = element("article", undefined, "message " + (role === "You" ? "user" : "agent"));
  article.append(element("strong", role), element("p", text));
  const log = byId("messages");
  byId("chat-empty").hidden = true;
  log.append(article);
  log.scrollTop = log.scrollHeight;
}

function addEvent(event) {
  const log = byId("events");
  const row = element("article", undefined, "event");
  row.dataset.eventId = String(event.id);
  row.dataset.eventType = event.type;
  const data = event.data || {};
  const title = element("div", undefined, "event-title");
  title.append(element("strong", event.type), element("code", "#" + event.id));
  row.append(title);
  const meta = [
    data.tool, data.model, data.outcome, data.error_type,
    data.exit_code === null || data.exit_code === undefined ? null : "exit " + data.exit_code,
  ].filter(Boolean).join(" · ");
  if (meta) row.append(element("p", meta, "event-meta"));
  for (const field of ["args", "stdout", "stderr"]) {
    if (data[field] === undefined) continue;
    const detail = element("details");
    const value = typeof data[field] === "string" ? data[field] : JSON.stringify(data[field], null, 2);
    detail.append(element("summary", field === "args" ? "Arguments" : field), element("pre", value));
    row.append(detail);
  }
  byId("events-empty").hidden = true;
  const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 36;
  log.append(row);
  if (follow) log.scrollTop = log.scrollHeight;
}

async function finishResult(version) {
  if (!pendingResult) return;
  const rid = pendingResult;
  const op = await api("result/" + encodeURIComponent(rid));
  if (version !== streamVersion || pendingResult !== rid || op.state !== "finished") return;
  const result = op.result;
  pendingResult = null;
  settings.run_id = null;
  settings.outcome = result.outcome;
  if (result.text) addMessage("Agent", result.text);
  if (result.error && result.outcome !== "cancelled") {
    flash(result.error.message || "The run failed.");
  }
  render();
}

async function acceptFrame(frame, version) {
  const lines = frame.split("\n");
  if (lines.includes("event: error")) throw new Error("Event stream interrupted.");
  const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
  if (!data || version !== streamVersion) return;
  const event = JSON.parse(data);
  if (!Number.isInteger(event.id) || event.id <= cursor) return;
  cursor = event.id;
  retryDelay = 350;
  addEvent(event);
  if (event.type === "result" && event.data?.request_id === settings.run_id) {
    pendingResult = settings.run_id;
    await finishResult(version);
  }
}

async function startStream() {
  stopStream();
  if (!settings.session_id) return;
  const version = streamVersion;
  const controller = new AbortController();
  streamController = controller;
  setSignal("stream-state", cursor ? "Reconnecting…" : "Opening stream…", "busy");
  try {
    await finishResult(version);
    if (version !== streamVersion) return;
    const response = await fetch("/local/events?after=" + cursor, {
      signal: controller.signal,
      headers: { "X-RAH-UI": apiKey, "Last-Event-ID": String(cursor) },
    });
    if (!response.ok || !response.body) throw new Error("Event stream unavailable.");
    setSignal("stream-state", "Streaming", "active");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      while (version === streamVersion) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) !== -1) {
          const frame = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          await acceptFrame(frame, version);
        }
        if (buffer.length > 131072) throw new Error("Event exceeds the stream limit.");
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
  } catch (error) {
    if (version !== streamVersion || error.name === "AbortError") return;
    setSignal("stream-state", "Stream interrupted", "closed");
  } finally {
    if (version === streamVersion && settings.session_id) {
      if (settings.run_id || pendingResult) {
        setSignal("stream-state", "Reconnecting…", "busy");
        retryTimer = setTimeout(startStream, retryDelay);
        retryDelay = Math.min(4000, retryDelay * 2);
      } else {
        setSignal("stream-state", "Stream idle");
      }
    }
  }
}

function submit(id, fn) {
  byId(id).addEventListener("submit", event => {
    event.preventDefault();
    action(fn);
  });
}

submit("connection-form", async () => {
  if (settings.connected) {
    adopt(await api("disconnect", {}));
  } else {
    const state = await api("connect", { server: byId("server").value, token: byId("token").value });
    byId("messages").replaceChildren(byId("chat-empty"));
    byId("chat-empty").hidden = false;
    adopt(state);
  }
});

byId("account-form").addEventListener("submit", event => {
  event.preventDefault();
  action(async () => {
    try {
      const state = await api("account", {
        server: byId("server").value,
        username: byId("username").value,
        password: byId("password").value,
        create_account: event.submitter?.id === "register",
      });
      byId("messages").replaceChildren(byId("chat-empty"));
      byId("chat-empty").hidden = false;
      adopt(state);
    } finally {
      byId("password").value = "";
    }
  });
});
byId("logout").addEventListener("click", () => action(async () => adopt(await api("logout", {}))));

submit("mount-form", async () => {
  setSignal("tunnel-state", "Opening tunnel…", "busy");
  const mode = document.querySelector('input[name="mount-mode"]:checked').value;
  adopt(await api("mount", { path: byId("folder").value, mode }));
});
byId("folder").addEventListener("input", render);
byId("unmount").addEventListener("click", () => action(async () => adopt(await api("unmount", {}))));

submit("message-form", async () => {
  const text = byId("prompt").value.trim();
  if (!text) return;
  adopt(await api("send", { text }));
  addMessage("You", text);
  byId("prompt").value = "";
  startStream();
});
byId("cancel").addEventListener("click", () => action(async () => {
  adopt(await api("cancel", {}));
  startStream();
}));
byId("reconnect").addEventListener("click", startStream);

const picker = byId("directory-picker");
async function openDirectory(path) {
  const version = ++directoryVersion;
  const error = byId("directory-error");
  const choose = byId("choose-directory");
  const pathInput = byId("directory-path");
  const open = byId("directory-form").querySelector("button[type=submit]");
  pathInput.disabled = open.disabled = true;
  choose.disabled = true;
  error.hidden = true;
  try {
    const result = await api("dirs" + (path ? "?path=" + encodeURIComponent(path) : ""));
    if (version !== directoryVersion || !picker.open) return;
    chosenFolder = result.path;
    pathInput.value = chosenFolder;
    const nav = byId("directory-roots");
    nav.replaceChildren();
    const button = (title, target) => {
      const item = element("button", title, "secondary compact");
      item.type = "button";
      item.addEventListener("click", () => openDirectory(target));
      return item;
    };
    if (result.parent !== result.path) nav.append(button("Up", result.parent));
    for (const root of result.roots) nav.append(button(root, root));
    const list = byId("directories");
    list.replaceChildren();
    for (const directory of result.directories) {
      const entry = element("li");
      entry.append(button(directory.name, directory.path));
      list.append(entry);
    }
    if (!result.directories.length) list.append(element("li", "No subdirectories", "empty"));
    choose.disabled = false;
  } catch (failure) {
    if (version !== directoryVersion) return;
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    if (version === directoryVersion) pathInput.disabled = open.disabled = false;
  }
}

byId("browse").addEventListener("click", () => {
  picker.showModal();
  openDirectory(byId("folder").value);
});
byId("directory-form").addEventListener("submit", event => {
  event.preventDefault();
  openDirectory(byId("directory-path").value);
});
byId("directory-path").addEventListener("input", () => {
  byId("choose-directory").disabled = true;
});
byId("choose-directory").addEventListener("click", () => {
  byId("folder").value = chosenFolder;
  picker.close();
  render();
});

window.addEventListener("pagehide", () => {
  stopStream();
  if (!navigator.sendBeacon("/local/pagehide", apiKey)) {
    fetch("/local/disconnect", { method: "POST", keepalive: true, headers: { "X-RAH-UI": apiKey } }).catch(() => {});
  }
});

// Preserve the browser's cursor and outstanding result while refreshing the tunnel status.
setInterval(async () => {
  if (!settings.connected || acting) return;
  const sid = settings.session_id;
  try {
    const state = await api("state");
    if (settings.session_id !== sid || acting) return;
    if (!state.connected) {
      adopt(state);
      return;
    }
    if (state.session_id !== sid) return;
    settings.tunnel = state.tunnel;
    render();
  } catch { /* The stream supplies connection feedback. */ }
}, 3000);

render();
Promise.all([api("settings"), api("state")]).then(([defaults, state]) => {
  byId("server").value = defaults.server;
  byId("token").value = defaults.token;
  adopt(state);
  if (state.run_id) startStream();
}).catch(error => flash(error.message));
