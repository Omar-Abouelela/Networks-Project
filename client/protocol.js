const RelayProtocol = (() => {
  "use strict";

  const bytes = new TextEncoder();
  const headerKeys = new Set(["type", "id", "seq", "from", "to", "client_ts", "iv", "payload", "ciphertext", "protocol"]);
  const isChat = (type) => type === "chat" || type === "group_chat";
  const field = (value) => encodeURIComponent(value ?? "").replace(/[!'()*]/g,
    (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`);

  function encode(message, protocol) {
    if (protocol !== "protocol_b") return JSON.stringify(message);
    const { type, id, seq, from, to, group, client_ts, iv, payload, ciphertext } = message;
    const chat = isChat(type);
    const extras = chat ? {} : Object.fromEntries(Object.entries(message).filter(([key]) => !headerKeys.has(key)));
    const body = chat ? String((iv ? ciphertext : payload) ?? "")
      : Object.keys(extras).length ? JSON.stringify(extras) : "";
    const target = type === "group_chat" ? group : to;
    const header = ["PB1", type, id, seq, from, target, client_ts, chat ? iv : "", bytes.encode(body).length];
    return `${header.map(field).join("|")}|${body}`;
  }

  function decode(raw) {
    if (!raw.startsWith("PB1|")) return JSON.parse(raw);
    const header = [];
    let start = 0;
    for (let i = 0; i < 9; i += 1) {
      const end = raw.indexOf("|", start);
      if (end < 0) throw new Error("Incomplete Protocol B header");
      header.push(decodeURIComponent(raw.slice(start, end)));
      start = end + 1;
    }
    const [, type, id, seq, from, target, clientTs, iv, length] = header;
    const body = raw.slice(start);
    if (!type || !/^\d+$/.test(length) || Number(length) !== bytes.encode(body).length) {
      throw new Error("Invalid Protocol B frame");
    }
    const message = { type, protocol: "protocol_b" };
    if (id) message.id = id;
    if (seq) message.seq = Number(seq);
    if (from) message.from = from;
    if (clientTs) message.client_ts = Number(clientTs);
    if (target) message[type === "group_chat" ? "group" : "to"] = target;
    if (isChat(type)) {
      if (iv) Object.assign(message, { iv, ciphertext: body });
      else message.payload = body;
    } else if (body) {
      const extra = JSON.parse(body);
      if (!extra || typeof extra !== "object" || Array.isArray(extra)) throw new Error("Invalid control frame");
      for (const [key, value] of Object.entries(extra)) {
        if (!headerKeys.has(key)) Object.defineProperty(message, key, { value, enumerable: true });
      }
    }
    return message;
  }

  return { encode, decode };
})();

if (typeof module !== "undefined") module.exports = RelayProtocol;
