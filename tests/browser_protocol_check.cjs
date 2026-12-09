// Uses the exact browser codec and Web Crypto modules with four WebSocket clients.
const assert = require("node:assert/strict");
const Wire = require("../client/protocol.js");
const Crypto = require("../client/crypto.js");
const base = process.argv[2] || "http://127.0.0.1:8000";
const prefix = `check-${Date.now()}`;
const protocolA = "protocol_a";
const protocolB = "protocol_b";

async function compareEncryption(key, payload) {
  const frame = { type: "chat", id: "size-check", seq: 1, to: "receiver" };
  const size = (data) => Buffer.byteLength(Wire.encode({ ...frame, ...data }, protocolA));
  const samples = [];
  let encrypted;
  for (let i = 0; i < 30; i += 1) {
    const start = performance.now();
    encrypted = await Crypto.encrypt(key, payload);
    assert.equal(await Crypto.decrypt(key, encrypted.ciphertext, encrypted.iv), payload);
    samples.push(performance.now() - start);
  }
  const average = samples.reduce((total, value) => total + value, 0) / samples.length;
  console.log(`A frame, 48-byte body: ${size({ payload })} bytes plain, ${size(encrypted)} bytes encrypted; AES-GCM encrypt + decrypt mean ${average.toFixed(3)} ms (30 trials, key already derived).`);
}

async function connect(name, protocol) {
  const url = new URL(`/ws/${name}?protocol=${protocol}`, base);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url);
  const inbox = [];
  function send(data) { socket.send(Wire.encode(data, protocol)); }
  socket.addEventListener("message", ({ data }) => {
    const message = Wire.decode(data);
    if (message.type === "ping") send({ type: "pong" });
    else inbox.push({ data, message });
    if (message.type === "chat" && message.id) send({ type: "received", id: message.id });
  });
  await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error(`Could not connect ${name}`)), 3500);
    socket.addEventListener("open", () => { clearTimeout(timeout); resolve(); }, { once: true });
    socket.addEventListener("error", () => { clearTimeout(timeout); reject(new Error(`Socket failed: ${name}`)); }, { once: true });
  });
  async function get(type, id) {
    const deadline = Date.now() + 3500;
    while (Date.now() < deadline) {
      const i = inbox.findIndex(({ message }) => message.type === type && (id === undefined || id === message.id));
      if (i >= 0) {
        const { data, message } = inbox.splice(i, 1)[0];
        assert.equal(data.startsWith("PB1|"), protocol === protocolB);
        return message;
      }
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    throw new Error(`${name}: missing ${type} ${id || ""}`);
  }
  return { name, socket, send, get, inbox };
}

async function main() {
  const peers = [];
  async function add(name, protocol) {
    const peer = await connect(`${prefix}-${name}`, protocol);
    peers.push(peer);
    return peer;
  }
  try {
    const sender = await add("a", protocolB);
    const listener = await add("b", protocolA);
    const third = await add("c", protocolB);
    const outsider = await add("outside", protocolA);
    const special = 'hi | \t\n"quotes" \\ \u0645\u0631\u062d\u0628\u0627 \u{1F44B}  ';
    sender.send({ type: "chat", id: "direct", seq: 1, to: listener.name, payload: special });
    assert.equal((await listener.get("chat", "direct")).payload, special);
    assert.equal((await sender.get("ack", "direct")).delivered_live, true);
    listener.send({ type: "chat", id: "reply", seq: 1, to: sender.name, payload: "back" });
    assert.equal((await sender.get("chat", "reply")).payload, "back");
    assert.equal((await listener.get("ack", "reply")).delivered_live, true);

    const group = `${prefix}|group`;
    sender.send({ type: "group_create", group, members: [listener.name, third.name] });
    for (const peer of [sender, listener, third]) assert.equal((await peer.get("group_created")).group, group);

    const secret = `plain-never-in-metrics-${prefix}`;
    const [senderKey, listenerKey, thirdKey] = await Promise.all(
      Array.from({ length: 3 }, () => Crypto.deriveKey("relay-demo-test-passphrase")),
    );
    const encrypted = await Crypto.encrypt(senderKey, secret);
    sender.send({ type: "group_chat", group, id: "encrypted", seq: 1, ...encrypted });
    for (const [peer, key] of [[listener, listenerKey], [third, thirdKey]]) {
      const message = await peer.get("group_chat", "encrypted");
      assert.equal(message.group, group);
      assert.equal(message.payload, undefined);
      assert.equal(await Crypto.decrypt(key, message.ciphertext, message.iv), secret);
    }
    assert.equal((await sender.get("ack", "encrypted")).group, group);
    third.socket.close();
    await new Promise((resolve) => third.socket.addEventListener("close", resolve, { once: true }));
    const later = await Crypto.encrypt(senderKey, "missed group message");
    sender.send({ type: "group_chat", group, id: "offline", seq: 2, ...later });
    await sender.get("ack", "offline");
    const returning = await add("c", protocolB);
    const replay = await returning.get("group_chat", "offline");
    assert.equal(await Crypto.decrypt(thirdKey, replay.ciphertext, replay.iv), "missed group message");
    assert.equal(outsider.inbox.some(({ message }) => ["chat", "group_chat", "group_created"].includes(message.type)), false);
    assert.equal(returning.inbox.some(({ message }) => message.id === "encrypted"), false);

    const raw = await (await fetch(new URL("/api/metrics", base))).text();
    assert.ok(!raw.includes(secret) && !raw.includes(encrypted.ciphertext));
    const { recent_logs: logs } = JSON.parse(raw);
    assert.ok(logs.some((entry) => entry.recipient === `group:${group}` && entry.ciphertext_bytes > 0 && entry.protocol === protocolB));
    assert.ok(logs.some((entry) => entry.recipient === listener.name && entry.ciphertext_bytes === null && entry.payload_preview === "[redacted]"));
    console.log("Passed: A/B direct and reply, exact UTF-8, encrypted group across four clients, offline replay, outsider isolation and metrics privacy.");
    await compareEncryption(senderKey, "a".repeat(48));
  } finally {
    for (const peer of peers) peer.socket.close();
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
