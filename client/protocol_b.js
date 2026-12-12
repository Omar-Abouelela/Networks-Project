/**
 * protocol_b.js (Member 2) - browser codec for Protocol B ("PB1|...") frames.
 *
 * Wire format (identical to protocols/protocol_b.py):
 *
 *   PB1|type|id|seq|from|to|client_ts|iv|payload_len|<payload>
 *
 *  - The 8 header fields before the payload are percent-encoded, so they never
 *    contain a raw "|".
 *  - payload_len is the payload size in UTF-8 BYTES. Everything after the 9th
 *    "|" is the payload, so it may contain "|", newlines, quotes, backslashes,
 *    Arabic, emoji... with no escaping. A wrong length means a truncated or
 *    corrupted frame and is rejected.
 *  - Chat frames (chat / group_chat) carry the text - or base64 ciphertext when
 *    "iv" is set - as the payload. Control frames carry their extra fields as a
 *    small JSON object in the payload.
 *
 * decode() returns the same object shape as JSON.parse() of a Protocol A frame,
 * so the rest of app.js does not care which protocol a frame arrived in.
 */

const ProtocolB = (() => {
  const MAGIC = "PB1";
  const SEP = "|";
  const HEADER_FIELDS = 9; // MAGIC .. payload_len
  const CHAT_TYPES = ["chat", "group_chat"];
  // Keys that live in the header of a control frame; the rest become JSON extras.
  const CONTROL_HEADER_KEYS = ["type", "id", "seq", "from", "to", "client_ts", "protocol"];
  const encoder = new TextEncoder();

  const esc = (value) => (value === undefined || value === null ? "" : encodeURIComponent(String(value)));
  const byteLength = (text) => encoder.encode(text).length;

  /** True if this raw WebSocket text frame is a Protocol B frame. */
  function matches(raw) {
    return typeof raw === "string" && raw.startsWith(MAGIC + SEP);
  }

  /** True for frames that should be sent in Protocol B (chat data); control frames stay JSON. */
  function isDataFrame(frame) {
    return CHAT_TYPES.includes(frame.type);
  }

  /** Parse a "PB1|..." frame into a normalized object. Throws Error if malformed. */
  function decode(raw) {
    if (!matches(raw)) throw new Error("Not a Protocol B frame.");
    const fields = [];
    let pos = 0;
    for (let i = 0; i < HEADER_FIELDS; i++) {
      const next = raw.indexOf(SEP, pos);
      if (next === -1) throw new Error("Malformed Protocol B frame (wrong field count).");
      fields.push(raw.slice(pos, next));
      pos = next + 1;
    }
    const body = raw.slice(pos);
    const [, type, id, seq, from, target, ts, iv, plen] = fields;

    if (!/^\d+$/.test(plen)) throw new Error("Protocol B payload length is not a number.");
    if (byteLength(body) !== Number(plen)) {
      throw new Error("Protocol B payload length mismatch (truncated or corrupted frame).");
    }

    const msg = { type: decodeURIComponent(type), protocol: "protocol_b" };
    if (id) msg.id = decodeURIComponent(id);
    if (seq) {
      msg.seq = Number(seq);
      if (!Number.isFinite(msg.seq)) throw new Error("Protocol B seq must be numeric.");
    }
    if (ts) {
      msg.client_ts = Number(ts);
      if (!Number.isFinite(msg.client_ts)) throw new Error("Protocol B client_ts must be numeric.");
    }
    if (from) msg.from = decodeURIComponent(from);

    if (CHAT_TYPES.includes(msg.type)) {
      if (target) msg[msg.type === "group_chat" ? "group" : "to"] = decodeURIComponent(target);
      if (iv) {
        msg.iv = decodeURIComponent(iv);
        msg.ciphertext = body;
      } else {
        msg.payload = body;
      }
    } else {
      if (target) msg.to = decodeURIComponent(target);
      if (body) {
        let extras;
        try { extras = JSON.parse(body); }
        catch { throw new Error("Protocol B control frame body is not valid JSON."); }
        if (!extras || typeof extras !== "object" || Array.isArray(extras)) {
          throw new Error("Protocol B control frame body must be a JSON object.");
        }
        for (const [key, value] of Object.entries(extras)) {
          if (!(key in msg)) msg[key] = value; // extras never override header fields
        }
      }
    }
    return msg;
  }

  /** Serialize a message object into a "PB1|..." frame. */
  function encode(message) {
    const type = String(message.type || "chat");
    let target;
    let iv = "";
    let body;
    if (CHAT_TYPES.includes(type)) {
      target = type === "group_chat" ? message.group : message.to;
      if (message.iv) {
        iv = String(message.iv);
        body = message.ciphertext;
      } else {
        body = message.payload;
      }
      body = body === undefined || body === null ? "" : String(body);
    } else {
      target = message.to;
      const extras = {};
      for (const [key, value] of Object.entries(message)) {
        if (!CONTROL_HEADER_KEYS.includes(key)) extras[key] = value;
      }
      body = Object.keys(extras).length ? JSON.stringify(extras) : "";
    }
    const header = [
      MAGIC, esc(type), esc(message.id), esc(message.seq), esc(message.from),
      esc(target), esc(message.client_ts), esc(iv), String(byteLength(body))
    ];
    return header.join(SEP) + SEP + body;
  }

  return { matches, isDataFrame, decode, encode };
})();

// Lets the same file be used by the web page (window.ProtocolB) and by tests in Node.
if (typeof module !== "undefined") module.exports = ProtocolB;