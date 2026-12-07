# CSEN 503 — Real-Time Client-Server Messaging System

**Course:** CSEN 503 (Winter 2026)  
**Instructor:** Amr Saber  

## Overview
A real-time client-server messaging application where a laptop acts as the central server and team members' mobile phones connect as clients over a local Wi-Fi/hotspot network.

## Project Structure
```text
csen503-messaging/
├── server/          # FastAPI server, connection manager, routing, metrics, and storage
├── protocols/       # Application-layer protocol implementations (Protocol A & Protocol B)
├── client/          # Mobile-friendly web interface (HTML/CSS/JS)
├── docs/            # 3-page Design Document PDF
├── tests/           # Performance evaluation & reliability scripts
├── requirements.txt # Python dependencies
└── README.md        # Project overview and run instructions
```

## How to Run

### 1. Create and activate a virtual environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Start the server
```powershell
uvicorn server.main:app --host 0.0.0.0 --port 8000
```

### 3. Connect from phones
1. Find your laptop's local IPv4 address using `ipconfig`.
2. Make sure your laptop and phones are on the same local Wi-Fi / hotspot.
3. Open `http://<LAPTOP_IP>:8000` in each phone's browser.

### Chat and grading demo

- Use different client IDs. On a narrow screen with no chat open, tap **Show chats**.
- In a conversation, use the Protocol menu to choose JSON (A) or the custom `PB1` format (B). Changing it while connected reconnects the same client ID. Direct and group chat can exchange messages between clients using different formats.
- `/metrics` shows live counts, throughput, and the received chat format. Plain text stays hidden. For browser-encrypted messages the dashboard displays the ciphertext byte count. The dashboard latency estimate is phone send to server receive and can be affected by clock differences.
- Group encryption uses browser Web Crypto: clients enter the same passphrase outside the app's protocol. Use `localhost` for a computer-only rehearsal. To test on phones, serve the app with HTTPS and a certificate the phones already trust for that address. The plain HTTP LAN URL is only suitable for the non-encrypted demo.
- For the encryption grading check, set `$env:RELAY_DEMO_CIPHERTEXT = '1'` before starting Uvicorn. The **server terminal** then prints a short ciphertext preview for encrypted test messages. The `/metrics` page and API still expose only the byte count. Remove the setting with `Remove-Item Env:RELAY_DEMO_CIPHERTEXT` after the demo.
- Chat history and the outgoing queue are kept separately per client ID in this browser. Client IDs are demo labels, not authenticated accounts. Older browser-wide histories are not imported because they can contain data from multiple IDs. An exported log can contain decrypted text when the passphrase is present and correct; share that file accordingly.

### Verification and report

```powershell
python -m tests.test_server_core
python -m protocols.test_protocols
python -m tests.test_groups
python -m tests.benchmark_protocols
```

With the local server running, Node.js 22 or newer can also run `node tests/browser_protocol_check.cjs http://127.0.0.1:8000`. This uses the same codec and encryption code as the web client. Before grading, repeat the full run with the actual phones and network, including airplane mode and encrypted group delivery.

[Three-page design document](docs/design-document.pdf) · [Editable design notes](docs/design-document.md)
