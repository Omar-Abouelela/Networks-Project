(() => {
  "use strict";

  const STORE_KEY = "csen503.relay.client.v1";
  const LAST_ID_KEY = "csen503.relay.client.v2.last-id";
  const defaults = { clientId: "", direct: {}, groups: {}, pending: [], sequences: {} };
  const elements = Object.fromEntries([
    "connection-form", "client-id", "server-url", "connection-toggle", "connection-indicator", "connection-status",
    "self-avatar", "self-name", "recipient-id", "new-chat-form", "group-toggle", "group-form", "group-name",
    "empty-sidebar-toggle",
    "group-members", "group-cancel", "thread-list", "chat-count", "online-users", "online-count", "empty-state",
    "conversation", "conversation-avatar", "conversation-title", "conversation-subtitle", "message-list",
    "message-form", "message-input", "send-button", "protocol-select", "encrypt-toggle", "passphrase-wrap",
    "passphrase", "unlock-messages", "notice", "export-button", "mobile-sidebar-toggle", "workspace"
  ].map((id) => [id, document.getElementById(id)]));

  let state = readState(lastId());
  let activeConversation = null;
  let socket = null;
  let manuallyDisconnected = true;
  let retryTimer = null;
  let retryCount = 0;
  let presenceTimer = null;
  let onlineUsers = new Set();
  let keyForPassphrase = "";
  let derivedKey = null;
  let noticeTimer = null;
  // Time of the last sign of life from the current socket (any frame, or the
  // start of a connection attempt). The server pings every 2 s, so a long gap
  // means the connection died silently, e.g. the phone went into airplane mode.
  let lastActivity = 0;
  const SILENCE_LIMIT_MS = 7000;

  function lastId() {
    try { return localStorage.getItem(LAST_ID_KEY) || JSON.parse(localStorage.getItem(STORE_KEY) || "{}").clientId || ""; }
    catch { return ""; }
  }

  function profileKey(id) { return `csen503.relay.client.v2.profile:${encodeURIComponent(id)}`; }

  function readState(id) {
    try {
      const saved = id ? JSON.parse(localStorage.getItem(profileKey(id)) || "{}") : {};
      return {
        ...defaults,
        clientId: id,
        direct: Object.assign(Object.create(null), saved.direct),
        groups: Object.assign(Object.create(null), saved.groups),
        pending: Array.isArray(saved.pending) ? saved.pending : [],
        sequences: saved.sequences && typeof saved.sequences === "object" ? saved.sequences : {}
      };
    } catch {
      return { ...defaults, clientId: id, direct: Object.create(null), groups: Object.create(null), pending: [], sequences: {} };
    }
  }

  function saveState() {
    if (!state.clientId) return;
    try { localStorage.setItem(profileKey(state.clientId), JSON.stringify(state)); }
    catch { showNotice("This browser could not save the local conversation history.", true); }
  }

  function currentId() { return elements["client-id"].value.trim(); }
  function isConnected() { return Boolean(socket && socket.readyState === WebSocket.OPEN); }
  function currentMessages() {
    if (!activeConversation) return [];
    return activeConversation.kind === "group"
      ? (state.groups[activeConversation.id]?.messages || [])
      : (state.direct[activeConversation.id] || []);
  }

  function normalizeId(value) { return String(value || "").trim(); }
  function initials(value) {
    const clean = normalizeId(value);
    return clean ? clean.slice(0, 2).toUpperCase() : "?";
  }

  function showNotice(message, isError = false) {
    elements.notice.textContent = message;
    elements.notice.classList.toggle("error", isError);
    elements.notice.hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { elements.notice.hidden = true; }, 4800);
  }

  function setConnection(label, mode = "off") {
    elements["connection-status"].textContent = label;
    elements["connection-indicator"].className = `status-dot${mode === "on" ? " is-on" : mode === "waiting" ? " is-waiting" : ""}`;
    elements["connection-toggle"].textContent = mode === "on" ? "Disconnect" : mode === "waiting" ? "Cancel" : "Connect";
    elements["connection-toggle"].disabled = false;
    elements["client-id"].disabled = mode !== "off";
    elements["server-url"].disabled = mode !== "off";
    elements["message-input"].disabled = !activeConversation;
    elements["send-button"].disabled = !activeConversation;
  }

  function getServerBase() {
    const typed = elements["server-url"].value.trim();
    if (typed) return typed.replace(/\/+$/, "");
    if (location.protocol === "http:" || location.protocol === "https:") return location.origin;
    return "http://localhost:8000";
  }

  function webSocketUrl(clientId, protocol) {
    let base;
    try { base = new URL(getServerBase()); }
    catch { throw new Error("Enter a valid server address, such as http://192.168.1.10:8000."); }
    if (!["http:", "https:", "ws:", "wss:"].includes(base.protocol)) {
      throw new Error("The server address must start with http:// or https://.");
    }
    base.protocol = base.protocol === "https:" ? "wss:" : base.protocol === "http:" ? "ws:" : base.protocol;
    base.pathname = `/ws/${encodeURIComponent(clientId)}`;
    base.search = "";
    base.searchParams.set("protocol", protocol);
    base.hash = "";
    return base.toString();
  }

  function connect() {
    const id = currentId();
    if (!id || /[\/\\\s]/.test(id)) {
      showNotice("Use a client ID without spaces or slashes.", true);
      elements["client-id"].focus();
      return;
    }
    switchProfile(id);
    try { localStorage.setItem(LAST_ID_KEY, id); } catch { /* optional convenience */ }
    elements["self-name"].textContent = id;
    elements["self-avatar"].textContent = initials(id);
    manuallyDisconnected = false;
    clearTimeout(retryTimer);
    setConnection("Connecting…", "waiting");

    const previous = socket;
    lastActivity = Date.now();
    let connection;
    try {
      const protocol = elements["protocol-select"].value;
      connection = new WebSocket(webSocketUrl(id, protocol));
      connection.relayProtocol = protocol;
      socket = connection;
    } catch (error) {
      manuallyDisconnected = true;
      setConnection("Could not start connection");
      showNotice(error.message || "Could not connect to the server.", true);
      return;
    }
    if (previous && previous.readyState < WebSocket.CLOSING) previous.close(1000, "Switch protocol");

    connection.addEventListener("open", () => {
      if (socket !== connection) return;
      retryCount = 0;
      setConnection("Connected", "on");
      showNotice("Connected. Your group list and any stored group messages will sync automatically.");
      fetchPresence();
      startPresencePolling();
      flushPending();
      const syncGroups = groupSyncState();
      if (Object.keys(syncGroups).length) sendFrame({ type: "group_sync", groups: syncGroups });
    });
    connection.addEventListener("message", (event) => {
      if (socket !== connection) return;
      lastActivity = Date.now();
      handleFrame(event.data);
    });
    connection.addEventListener("error", () => { if (socket === connection) setConnection("Connection interrupted", "waiting"); });
    connection.addEventListener("close", (event) => {
      if (socket !== connection) return;
      stopPresencePolling();
      onlineUsers = new Set();
      renderOnlineUsers();
      if (manuallyDisconnected || (event.code === 1000 && event.reason === "Replaced by new connection")) {
        manuallyDisconnected = true;
        setConnection("Disconnected");
        return;
      }
      scheduleReconnect();
    });
  }

  function disconnect() {
    manuallyDisconnected = true;
    clearTimeout(retryTimer);
    stopPresencePolling();
    if (socket && socket.readyState < WebSocket.CLOSING) socket.close(1000, "User disconnected");
    socket = null;
    onlineUsers = new Set();
    setConnection("Disconnected");
    renderOnlineUsers();
  }

  function scheduleReconnect() {
    if (manuallyDisconnected) return;
    retryCount += 1;
    // Short, capped backoff (0.5 s, 1 s, 2 s, then every 3 s): the server is on
    // the same LAN, so a long wait only delays catching up after airplane mode.
    const wait = Math.min(3000, 500 * (2 ** Math.min(retryCount - 1, 3)));
    setConnection(`Reconnecting in ${Math.ceil(wait / 1000)}s`, "waiting");
    clearTimeout(retryTimer);
    retryTimer = setTimeout(connect, wait);
  }

  // Reconnect right away instead of waiting for the backoff timer.
  function reconnectNow() {
    if (manuallyDisconnected) return;
    clearTimeout(retryTimer);
    connect();
  }

  // Watchdog: a dead connection (no pings for SILENCE_LIMIT_MS) or a connection
  // attempt that hangs is replaced with a fresh one.
  setInterval(() => {
    if (manuallyDisconnected || !socket || socket.readyState >= WebSocket.CLOSING) return;
    if (Date.now() - lastActivity > SILENCE_LIMIT_MS) reconnectNow();
  }, 1000);
  // The network came back (airplane mode off, Wi-Fi rejoined): the old socket
  // may look open but is dead, so always start a fresh one.
  window.addEventListener("online", reconnectNow);
  // A phone that was locked or in the background may have lost its socket.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (!isConnected() || Date.now() - lastActivity > 4000) reconnectNow();
  });

  function startPresencePolling() {
    stopPresencePolling();
    presenceTimer = setInterval(fetchPresence, 8000);
  }

  function stopPresencePolling() {
    if (presenceTimer) clearInterval(presenceTimer);
    presenceTimer = null;
  }

  async function fetchPresence() {
    const connection = socket;
    try {
      const response = await fetch(`${getServerBase()}/api/users`, { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json();
      if (socket !== connection || !isConnected()) return;
      updatePresence(Array.isArray(data.online_users) ? data.online_users : []);
    } catch { /* The WebSocket status remains the source of connection state. */ }
  }

  function updatePresence(users) {
    onlineUsers = new Set(users.map(normalizeId).filter(Boolean));
    renderOnlineUsers();
    if (activeConversation?.kind === "direct") {
      elements["conversation-subtitle"].textContent = onlineUsers.has(activeConversation.id)
        ? "Online · direct message"
        : "Direct message";
    }
  }

  function sendFrame(frame) {
    if (!isConnected()) return false;
    try {
      const protocol = socket.relayProtocol;
      socket.send(RelayProtocol.encode({ ...frame, protocol }, protocol));
      return true;
    } catch {
      return false;
    }
  }

  function flushPending() {
    if (!isConnected()) return;
    for (const item of [...state.pending]) {
      if (sendFrame(item)) {
        const message = findMessage(item.id);
        if (message) message.status = "sending";
      }
    }
    saveState();
    renderMessages();
  }

  function handleFrame(raw) {
    let frame;
    try { frame = RelayProtocol.decode(raw); }
    catch {
      showNotice("The server sent a message the browser could not read.", true);
      return;
    }
    if (!frame || typeof frame !== "object") return;

    switch (frame.type) {
      case "ping":
        sendFrame({ type: "pong", client_ts: Date.now() });
        return;
      case "pong":
        return;
      case "presence":
        updatePresence(Array.isArray(frame.online_users) ? frame.online_users : []);
        return;
      case "group_list":
        for (const item of (Array.isArray(frame.groups) ? frame.groups : [])) {
          if (!item?.group) continue;
          ensureGroup(item.group, item.members);
        }
        saveState();
        renderSidebar();
        return;
      case "group_created":
        if (frame.group) {
          ensureGroup(frame.group, frame.members);
          saveState();
          openConversation("group", frame.group);
          showNotice(`Group “${frame.group}” is ready.`);
        }
        return;
      case "group_error":
        showNotice(frame.error || `The group “${frame.group || ""}” could not be created.`, true);
        return;
      case "error":
        showNotice(frame.error || "The server could not process that message.", true);
        return;
      case "ack":
        handleAck(frame);
        return;
      case "group_chat":
        receiveMessage(frame, "group");
        return;
      case "chat":
        receiveMessage(frame, "direct");
        return;
      default:
        if (frame.from && (frame.payload !== undefined || frame.ciphertext !== undefined)) {
          receiveMessage(frame, "direct");
        }
    }
  }

  function groupSyncState() {
    const groups = {};
    for (const [groupId, group] of Object.entries(state.groups || {})) {
      const seqs = new Set(
        (group.messages || []).map((m) => m.group_seq).filter((s) => Number.isInteger(s) && s > 0)
      );
      let last = 0;
      while (seqs.has(last + 1)) last += 1;
      groups[groupId] = last;
    }
    return groups;
  }

  function ensureGroup(groupId, members = []) {
    const name = normalizeId(groupId);
    if (!name) return;
    if (!state.groups[name]) state.groups[name] = { members: [], messages: [] };
    const group = state.groups[name];
    group.members = [...new Set([...(group.members || []), ...(Array.isArray(members) ? members.map(normalizeId) : [])])];
    if (!Array.isArray(group.messages)) group.messages = [];
  }

  function receiveMessage(frame, kind) {
    const from = normalizeId(frame.from);
    const id = kind === "group" ? normalizeId(frame.group) : from;
    if (!id || (kind === "direct" && from === currentId())) return;
    if (kind === "group") ensureGroup(id);
    else if (!Array.isArray(state.direct[id])) state.direct[id] = [];
    const list = kind === "group" ? state.groups[id].messages : state.direct[id];
    const messageId = normalizeId(frame.id) || `${from}:${frame.group_seq || frame.seq || frame.client_ts || Date.now()}`;
    // Confirm every direct message to the server, even one we already have (a
    // resend after reconnect), so the server stops holding it for us.
    if (kind === "direct" && frame.id) sendFrame({ type: "received", id: frame.id });
    if (list.some((message) => message.id === messageId && message.from === from)) return;
    list.push({ ...frame, id: messageId, from, receivedAt: Date.now(), status: "received" });
    if (kind === "group" && frame.members) ensureGroup(id, frame.members);
    saveState();
    renderSidebar();
    if (activeConversation?.kind === kind && activeConversation.id === id) renderMessages();
  }

  function handleAck(frame) {
    const message = findMessage(frame.id);
    if (!message) return;
    if (frame.group || message.type === "group_chat") {
      message.status = "stored";
      if (Number.isFinite(frame.group_seq)) message.group_seq = frame.group_seq;
      state.pending = state.pending.filter((item) => item.id !== frame.id);
    } else if (frame.confirmed) {
      // The recipient's phone confirmed it has the message.
      message.status = "delivered";
      state.pending = state.pending.filter((item) => item.id !== frame.id);
    } else if (frame.delivered_live) {
      // The server pushed it to the recipient and now holds it until they confirm.
      if (message.status !== "delivered") message.status = "sent";
      state.pending = state.pending.filter((item) => item.id !== frame.id);
    } else {
      message.status = "queued";
    }
    saveState();
    renderSidebar();
    renderMessages();
  }

  function findMessage(id) {
    if (!id) return null;
    for (const list of Object.values(state.direct)) {
      const found = list.find((message) => message.id === id);
      if (found) return found;
    }
    for (const group of Object.values(state.groups)) {
      const found = group.messages.find((message) => message.id === id);
      if (found) return found;
    }
    return null;
  }

  function renderSidebar() {
    const entries = [
      ...Object.keys(state.direct).map((id) => ({ kind: "direct", id, messages: state.direct[id] || [] })),
      ...Object.entries(state.groups).map(([id, group]) => ({ kind: "group", id, messages: group.messages || [] }))
    ].sort((a, b) => (b.messages.at(-1)?.client_ts || b.messages.at(-1)?.receivedAt || 0) - (a.messages.at(-1)?.client_ts || a.messages.at(-1)?.receivedAt || 0));
    elements["chat-count"].textContent = String(entries.length);
    elements["thread-list"].replaceChildren();
    if (!entries.length) {
      const hint = document.createElement("div");
      hint.className = "thread-empty";
      hint.textContent = "Your direct chats and groups will appear here.";
      elements["thread-list"].append(hint);
    }
    for (const entry of entries) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `thread-item${activeConversation?.kind === entry.kind && activeConversation.id === entry.id ? " active" : ""}`;
      const avatar = document.createElement("span");
      avatar.className = `avatar${entry.kind === "group" ? " avatar-group" : ""}`;
      avatar.textContent = initials(entry.id);
      const copy = document.createElement("span");
      copy.className = "thread-copy";
      const title = document.createElement("strong");
      title.textContent = entry.id;
      const subtitle = document.createElement("small");
      subtitle.textContent = entry.kind === "group" ? `${(state.groups[entry.id].members || []).length} members · group` : "Direct message";
      copy.append(title, subtitle);
      button.append(avatar, copy);
      button.addEventListener("click", () => openConversation(entry.kind, entry.id));
      elements["thread-list"].append(button);
    }
    renderOnlineUsers();
  }

  function renderOnlineUsers() {
    const list = elements["online-users"];
    list.replaceChildren();
    const users = [...onlineUsers].sort((a, b) => a.localeCompare(b));
    elements["online-count"].textContent = String(users.length);
    if (!users.length) {
      const empty = document.createElement("li");
      empty.className = "online-empty";
      empty.textContent = isConnected() ? "No one else is online." : "Connect to see online users.";
      list.append(empty);
      return;
    }
    for (const id of users) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = `online-user${id === currentId() ? " self" : ""}`;
      const dot = document.createElement("span");
      dot.className = "online-presence";
      const name = document.createElement("span");
      name.textContent = id === currentId() ? `${id} · you` : id;
      button.append(dot, name);
      if (id !== currentId()) button.addEventListener("click", () => openDirect(id));
      item.append(button);
      list.append(item);
    }
  }

  function openDirect(id) {
    const peer = normalizeId(id);
    if (!peer || peer === currentId()) return;
    if (!Array.isArray(state.direct[peer])) state.direct[peer] = [];
    saveState();
    openConversation("direct", peer);
  }

  function switchProfile(id) {
    if (state.clientId === id) return;
    state = readState(id);
    activeConversation = null;
    derivedKey = null;
    keyForPassphrase = "";
    elements.passphrase.value = "";
    elements["encrypt-toggle"].checked = false;
    elements["passphrase-wrap"].hidden = true;
    elements["message-input"].value = "";
    elements["message-input"].disabled = true;
    elements["send-button"].disabled = true;
    elements["empty-state"].hidden = false;
    elements.conversation.hidden = true;
    elements["message-list"].replaceChildren();
    elements["self-name"].textContent = id || "Not connected";
    elements["self-avatar"].textContent = initials(id);
    renderSidebar();
  }

  function openConversation(kind, id) {
    activeConversation = { kind, id };
    elements["empty-state"].hidden = true;
    elements.conversation.hidden = false;
    elements["conversation-title"].textContent = id;
    elements["conversation-subtitle"].textContent = kind === "group"
      ? `${(state.groups[id]?.members || []).length} members · group chat`
      : onlineUsers.has(id) ? "Online · direct message" : "Direct message";
    elements["conversation-avatar"].textContent = initials(id);
    elements["conversation-avatar"].classList.toggle("avatar-group", kind === "group");
    elements["message-input"].disabled = false;
    elements["send-button"].disabled = false;
    elements["message-input"].placeholder = kind === "group" ? `Message ${id}…` : `Message ${id}…`;
    elements.workspace.classList.remove("sidebar-open");
    renderSidebar();
    renderMessages();
    elements["message-input"].focus();
  }

  function messageTime(message) {
    const stamp = Number(message.client_ts || message.receivedAt || Date.now());
    return new Date(stamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  async function displayText(message) {
    if (typeof message.payload === "string") return message.payload;
    if (message.ciphertext && message.iv) {
      const passphrase = elements.passphrase.value;
      if (!passphrase) return "🔒 Encrypted message · enter the shared passphrase to read";
      try {
        const key = await getEncryptionKey(passphrase);
        return await ChatCrypto.decrypt(key, message.ciphertext, message.iv);
      } catch (error) { return `🔒 ${error.message || "Could not decrypt · check the shared passphrase"}`; }
    }
    return "(empty message)";
  }

  function renderMessages() {
    const list = elements["message-list"];
    list.replaceChildren();
    const messages = currentMessages();
    if (!messages.length) {
      const empty = document.createElement("div");
      empty.className = "message-list-empty";
      const title = document.createElement("strong");
      title.textContent = "Start the conversation";
      const detail = document.createElement("span");
      detail.textContent = "Messages you send and receive are logged separately for this chat.";
      empty.append(title, detail);
      list.append(empty);
      return;
    }
    for (const message of messages) {
      const row = document.createElement("article");
      const mine = message.from === currentId() || message.clientMessage;
      row.className = `message-row${mine ? " mine" : ""}`;
      if (!mine && activeConversation.kind === "group") {
        const author = document.createElement("span");
        author.className = "message-author";
        author.textContent = message.from || "Unknown sender";
        row.append(author);
      }
      const bubble = document.createElement("div");
      bubble.className = "message-bubble";
      bubble.textContent = "…";
      const meta = document.createElement("div");
      meta.className = "message-meta";
      const time = document.createElement("span");
      time.textContent = messageTime(message);
      meta.append(time);
      if (mine) {
        const status = document.createElement("span");
        status.className = `message-status${["queued", "sending"].includes(message.status) ? " queued" : message.status === "failed" ? " failed" : ""}`;
        status.textContent = message.status === "delivered" ? "Delivered" : message.status === "stored" ? "Stored" : message.status === "queued" ? "Queued" : message.status === "sending" ? "Sending" : "Sent";
        meta.append(status);
      }
      row.append(bubble, meta);
      list.append(row);
      displayText(message).then((text) => { bubble.textContent = text; });
    }
    list.scrollTop = list.scrollHeight;
  }

  function nextSequence(kind, id) {
    const key = `${kind}:${id}`;
    const next = Number(state.sequences[key] || 0) + 1;
    state.sequences[key] = next;
    return next;
  }

  async function getEncryptionKey(passphrase) {
    if (typeof ChatCrypto === "undefined") throw new Error("Encryption support did not load.");
    if (!window.isSecureContext || !window.crypto?.subtle) {
      throw new Error("Encryption needs HTTPS or localhost. This LAN HTTP page cannot use the browser crypto API.");
    }
    if (!derivedKey || keyForPassphrase !== passphrase) {
      keyForPassphrase = passphrase;
      derivedKey = await ChatCrypto.deriveKey(passphrase);
    }
    return derivedKey;
  }

  function newId() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  }

  async function sendMessage(text) {
    const content = text;
    if (!content.trim() || !activeConversation) return;
    if (!currentId()) {
      showNotice("Enter your ID and connect before sending a message.", true);
      return;
    }
    const encrypted = elements["encrypt-toggle"].checked;
    const conversation = activeConversation;
    const profile = state;
    const messages = currentMessages();
    let secured = { payload: content };
    if (encrypted) {
      const passphrase = elements.passphrase.value;
      if (!passphrase) {
        showNotice("Enter the shared passphrase first.", true);
        elements.passphrase.focus();
        return;
      }
      try {
        const key = await getEncryptionKey(passphrase);
        secured = await ChatCrypto.encrypt(key, content);
      } catch (error) {
        showNotice(error.message || "Could not encrypt this message.", true);
        return;
      }
    }

    if (state !== profile) return;
    const { kind, id } = conversation;
    const frame = {
      type: kind === "group" ? "group_chat" : "chat",
      id: newId(),
      seq: nextSequence(kind, id),
      protocol: elements["protocol-select"].value,
      client_ts: Date.now(),
      ...secured,
      ...(kind === "group" ? { group: id } : { to: id })
    };
    const localMessage = { ...frame, from: currentId(), clientMessage: true, status: "queued" };
    messages.push(localMessage);
    state.pending.push(frame);
    const sent = sendFrame(frame);
    if (sent) localMessage.status = "sending";
    saveState();
    renderSidebar();
    renderMessages();
    if (activeConversation === conversation && elements["message-input"].value === text) {
      elements["message-input"].value = "";
      elements["message-input"].focus();
    }
    if (!sent) showNotice("Saved to your outbox. It will send after you reconnect.");
  }

  async function exportConversation() {
    if (!activeConversation) {
      showNotice("Open a conversation before exporting its log.", true);
      return;
    }
    const { kind, id } = activeConversation;
    const messages = [...currentMessages()];
    const profile = state;
    const passphrase = elements.passphrase.value;
    const lines = await Promise.all(messages.map(async (message) => {
      const stamp = new Date(Number(message.client_ts || message.receivedAt || Date.now())).toISOString();
      const sender = message.from || currentId() || "unknown";
      let body = message.payload ?? "";
      if (message.ciphertext && message.iv) {
        body = "[encrypted message]";
        if (passphrase) {
          try { body = await ChatCrypto.decrypt(await getEncryptionKey(passphrase), message.ciphertext, message.iv); }
          catch { /* Keep the encrypted placeholder when the key is unavailable or wrong. */ }
        }
      }
      return `[${stamp}] ${sender}: ${body}`;
    }));
    if (state !== profile) return;
    const blob = new Blob([`CSEN 503 ${kind} chat: ${id}\n\n${lines.join("\n")}\n`], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${id.replace(/[^a-z0-9_.-]/gi, "_")}-chat-log.txt`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  elements["connection-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    if (!manuallyDisconnected) disconnect();
    else connect();
  });
  elements["client-id"].value = state.clientId;
  elements["client-id"].addEventListener("input", () => { if (manuallyDisconnected) switchProfile(currentId()); });
  elements["self-name"].textContent = state.clientId || "Not connected";
  elements["self-avatar"].textContent = initials(state.clientId);
  if (location.protocol === "http:" || location.protocol === "https:") elements["server-url"].value = location.origin;
  renderSidebar();
  setConnection("Disconnected");

  elements["new-chat-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    const id = normalizeId(elements["recipient-id"].value);
    if (id === currentId()) { showNotice("Choose another client ID for a direct chat.", true); return; }
    if (!id) return;
    openDirect(id);
    elements["recipient-id"].value = "";
  });

  elements["group-toggle"].addEventListener("click", () => {
    elements["group-form"].hidden = !elements["group-form"].hidden;
    if (!elements["group-form"].hidden) elements["group-name"].focus();
  });
  elements["group-cancel"].addEventListener("click", () => { elements["group-form"].hidden = true; });
  elements["group-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    const group = normalizeId(elements["group-name"].value);
    const members = [...new Set(elements["group-members"].value.split(/[\s,;]+/).map(normalizeId).filter((id) => id && id !== currentId()))];
    if (!currentId() || !isConnected()) { showNotice("Connect first to create a group.", true); return; }
    if (!group) { showNotice("Choose a group name.", true); return; }
    if (state.groups[group]) { showNotice("A group with that name is already in your list.", true); return; }
    if (members.length < 2) { showNotice("Add at least two other member IDs; your ID makes three.", true); return; }
    const allMembers = [...members, currentId()];
    if (!sendFrame({ type: "group_create", group, members: allMembers })) {
      showNotice("The group request could not be sent. Check your connection.", true);
      return;
    }
    ensureGroup(group, allMembers);
    saveState();
    elements["group-form"].hidden = true;
    elements["group-name"].value = "";
    elements["group-members"].value = "";
    renderSidebar();
    showNotice("Group creation request sent.");
  });

  elements["message-form"].addEventListener("submit", (event) => {
    event.preventDefault();
    void sendMessage(elements["message-input"].value);
  });
  elements["message-input"].addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      elements["message-form"].requestSubmit();
    }
  });
  elements["encrypt-toggle"].addEventListener("change", () => {
    elements["passphrase-wrap"].hidden = !elements["encrypt-toggle"].checked;
    if (elements["encrypt-toggle"].checked) {
      elements.passphrase.focus();
      if (!window.isSecureContext || !window.crypto?.subtle) {
        showNotice("Encryption needs HTTPS or localhost. It will not work from the current LAN HTTP page.", true);
      }
    }
  });
  elements.passphrase.addEventListener("input", () => { derivedKey = null; keyForPassphrase = ""; });
  elements["unlock-messages"].addEventListener("click", async () => {
    const passphrase = elements.passphrase.value;
    if (!passphrase) { showNotice("Enter the shared passphrase first.", true); return; }
    try {
      const key = await getEncryptionKey(passphrase);
      const sample = currentMessages().find((message) => message.ciphertext && message.iv);
      if (sample) await ChatCrypto.decrypt(key, sample.ciphertext, sample.iv);
      renderMessages();
      showNotice(sample ? "Passphrase accepted for this conversation." : "Passphrase ready for new encrypted messages.");
    } catch (error) {
      showNotice(error.message || "That passphrase could not unlock this conversation.", true);
    }
  });
  elements["protocol-select"].addEventListener("change", () => {
    if (!manuallyDisconnected) connect();
    const label = elements["protocol-select"].value === "protocol_b" ? "Protocol B" : "Protocol A";
    showNotice(`${label} selected.`);
  });
  elements["export-button"].addEventListener("click", exportConversation);
  elements["empty-sidebar-toggle"].addEventListener("click", () => elements.workspace.classList.toggle("sidebar-open"));
  elements["mobile-sidebar-toggle"].addEventListener("click", () => elements.workspace.classList.toggle("sidebar-open"));
})();
