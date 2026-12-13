# Relay | Real-Time Messaging

CSEN 503 Computer Networks | Team design document

## 1. Network, transport and message formats

- **Network and link.** Phones and the server laptop join the same Wi-Fi or hotspot. Phones open the laptop's local IPv4 address on port 8000 (8443 with HTTPS for encrypted chat). HTTP serves the interface; the chat stays on a WebSocket connection to `/ws/<client-id>`.
- **Transport and server.** FastAPI uses asynchronous WebSocket sessions over TCP; each client has a separate connection. A two-second heartbeat (five-second timeout) detects unexpected drops within seven seconds. The metrics page shows active sockets, recent messages per second and a client-to-server timing estimate.
- **Protocol A.** A WebSocket text frame carries one JSON object. `type` selects the action (`chat`, `ack`, `received`, `group_create`, `group_chat`, `group_sync`, `presence`, `ping`/`pong`, `error`); `id` identifies a message; `seq` counts messages in a conversation; `to` or `group` is the destination. `payload` holds text, or `ciphertext` and `iv` hold the encrypted body and nonce.
- **Message types.** `chat` is a direct message. `ack` (server to sender) reports `delivered_live`: the recipient had it at once, or it was queued. `received` (recipient to server) confirms a direct message arrived. `group_create`, `group_chat` and `group_sync` create a group, send to it, and report the highest `group_seq` a phone holds; the server answers with `group_created`, `group_list` or `group_error`. `presence` lists online client IDs, `ping`/`pong` is the heartbeat, and `error` reports a rejected frame. `client_ts` is the sender's clock in ms; `from` is set by the server.
- **Protocol B.** Chat frames use a custom header and raw UTF-8 body. The decoder splits off nine separators, then checks the body length in UTF-8 bytes. Header fields are percent encoded. Control frames can carry JSON extras after the custom header.

`PB1|type|id|seq|from|target|client_ts|iv|byte_length|body`

- **Protocol B fields.** `PB1` marks and versions the format. `type`, `id`, `seq`, `from` and `client_ts` mean what they do in Protocol A. `target` is the recipient, or the group for `group_chat`. `iv` is the base64 AES-GCM nonce: empty for plain text, and when set the body is ciphertext. `byte_length` is the body size in UTF-8 bytes. `body` is everything after the ninth `|`, so it may hold `|`, newlines and Unicode unchanged. Control frames such as `ack` put extra fields in the body as JSON.

- **Protocol rule.** The server decodes both formats into the same internal events and sends chat and group events in the recipient's selected format. Presence and heartbeat use JSON control events.
- **How A and B differ.** Same events; only the encoding differs. A is self-describing and easy to extend, but repeats field names in every frame and JSON-escapes quotes, backslashes and newlines. B has a fixed header order and a byte count, so the body travels unescaped and a wrong count exposes a corrupted frame; adding a field changes the format, which the `PB1` prefix versions. For the same frame (browser codec), a 48-byte body takes 118 B in A and 85 B in B, and an encrypted one 185 B and 141 B; B is 24% to 28% smaller. No consistent speed winner (section 4).
- **Delivery.** The server assigns the sender from its connection, sends an acknowledgment, and retains unconfirmed direct messages until the recipient replies with `received` so airplane-mode drops replay in order on reconnect. Offline messages stay in a bounded in-memory queue and deduplicate by sender and message ID; the browser also suppresses repeated copies. A message arriving while a phone is still connecting is not replayed twice.

---

# Client and extra features

## 2. Member 3 | Browser client and mobile UI

- **Build and display.** `client/index.html` defines the interface, `styles.css` fits it to phones, and `app.js` opens the WebSocket, updates presence and keeps direct and group histories separate. The empty screen has a **Show chats** button so the chat list is reachable on mobile.
- **Send and recover.** The browser assigns a message ID, confirms direct messages with `received`, queues unsent items per client ID in local storage, and reconnects immediately on network recovery, page visibility, or a 7-second ping watchdog (capped 3-second backoff).
- **Protocol and crypto integration.** `client/protocol.js` encodes and decodes both formats. The selector reconnects with the chosen format so the server can replay before the user sends a new message. The client connects the passphrase and encryption UI to `client/crypto.js`.
- **Limit.** Browser history stays on that device and origin. IDs are labels rather than verified accounts. An encrypted log export requires the correct passphrase to include readable content.

## 3. Two additional features

- **Group chat.** A group needs at least three members. The server stores each group's messages in order, giving every message a `group_seq`, and keeps a per-member position. Group traffic uses its own message types and a `group` field, so it never mixes with direct chat, and non-members are rejected. Offline members receive missed messages in order on reconnect, and a repeated message ID is stored once but acknowledged again. **Design decision:** on connect, the phone sends `group_sync` with the highest `group_seq` it really holds, and the server replays from that number instead of trusting its own record. A send into a dead socket (airplane mode) can look successful, so the server's record can run ahead of the phone.
- **Group chat limits.** History and groups live in server memory and are lost on restart. Groups are fixed when created, with no adding or removing members later. History is not size-limited.
- **Symmetric end-to-end encryption.** Members type the same passphrase on their own phones. The browser derives a 256-bit AES-GCM key with Web Crypto: PBKDF2-HMAC-SHA256, 600,000 iterations, a fixed app salt. Each message gets a fresh random 12-byte nonce. The server only relays `ciphertext` and `iv`. The key is never sent, because every phone derives the same key from the same passphrase. AES-GCM also detects wrong keys and tampered messages. `crypto.js` supports optional additional authenticated data to bind a message to its chat and sender; the page does not use it yet.
- **Encryption limits.** One shared passphrase protects everyone: anyone who knows it can read all messages, a weak passphrase can be guessed offline, and there is no key rotation or forward secrecy when someone leaves. The server still sees who messages whom, when, and how large. Web Crypto needs HTTPS or localhost, so phones need an HTTPS setup for encrypted chat.
- **Metrics privacy.** Dashboard entries contain metadata and ciphertext size when available. Normal logs omit message bodies. The opt-in grading mode prints a short ciphertext preview only in the server terminal so the TA can compare it with readable text on the phones.

---

# Performance and verification

## 4. Performance evaluation and verification

- **Setup.** One Windows laptop, a fresh localhost Uvicorn server and two WebSocket clients. For each wire format the script sent 60 sequential messages and then a separate 60-message burst. Each message had a 48-byte UTF-8 body. It then closed a recipient socket, queued three more messages, retransmitted one ID and reconnected the recipient.

| Measurement | A / JSON | B / PB1 |
| --- | --- | --- |
| Median send-to-receive time | 0.39 ms | 0.40 ms |
| 95th percentile send-to-receive time | 0.72 ms | 0.53 ms |
| Burst receipt rate | 7,539.8 msg/s | 6,435.0 msg/s |
| Three-message reconnect replay | 2.45 ms | 2.67 ms |

- **Method.** One monotonic clock timestamps each send and receipt on the same host. Burst rate is the received count divided by the time from first send to last receipt. Offline timing starts before reconnect and ends at the third receipt. The script validates the body, sequence and duplicates.
- **Interpretation.** Both formats delivered all 60 burst messages and all three queued messages once. Rates differed in this run, but the timings are small and the comparison does not establish a consistent winner or predict Wi-Fi performance.
- **Encryption comparison.** For a 48-byte ASCII body in a fixed Protocol A event, the UTF-8 frame grew from 118 bytes in plaintext mode to 185 bytes in encrypted mode. Thirty runs with a derived key averaged 0.211 ms for encryption and decryption together on this laptop. The size includes the nonce and base64 representation; the time excludes key derivation and networking.
- **Wi-Fi + LAN run (`tests/perf_test.py`).** Measured across a Wi-Fi laptop server and Ethernet PC client (30 samples + 3 warm-up, 48-byte body, Protocol A). Group fan-out stays flat across 3–10 members, and the +71 B AES-GCM/IV overhead adds no extra packet round trips.

| Wi-Fi + LAN Metric (Protocol A, n = 30) | Median | Notes |
| --- | --- | --- |
| Direct chat delivery | 47.07 ms | p95 49.45 ms; ACK 3.29 ms |
| Group scalability (3 / 5 / 10 members) | 47.38 / 47.36 / 46.75 ms | Flat fan-out across sizes |
| Encrypted vs. plain (3-member group) | 47.19 ms vs. 47.26 ms | 239 B vs. 168 B frame |

- **Functional evidence.** Server checks, all 16 protocol/reliability tests and six group tests passed. Four local clients using the browser codec and Web Crypto verified mixed-format chat, encrypted group delivery and replay, outsider isolation, and that metrics hid content. Not a four-phone test.
- **Reproduction and demo.** Run `python -m tests.benchmark_protocols` and `python tests/perf_test.py --server http://<LAPTOP_IP>:8000`; see the README for other checks. Rehearse on the actual phones and trusted HTTPS setup, including the rubric's airplane-mode case. Open `/metrics` during the demo to show active connections and traffic live.
