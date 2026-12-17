# CSEN 503 — Real-Time Client-Server Messaging System

**Course:** CSEN 503 (Winter 2026)  
**Instructor:** Amr Saber  

## Overview
A real-time client-server messaging application where a laptop acts as the central server and team members' mobile phones connect as clients over a local Wi-Fi/hotspot network.

## Project Structure
```text
csen503-messaging/
├── server/          # FastAPI server: connection manager, group chat, live metrics dashboard
├── protocols/       # Protocol A (JSON) and Protocol B (PB1 frames), plus reliability:
│                    #   ACKs, delivery receipts, deduplication, offline queue
├── client/          # Mobile-friendly web UI, browser codecs for both protocols, Web Crypto
├── docs/            # 3-page design document (PDF and Markdown source)
├── tests/           # Tests, benchmarks and the real-network performance test
├── scripts/         # create_lan_tls.py: temporary HTTPS certificate for phone encryption
├── tools/           # build_design_pdf.py: rebuilds docs/design-document.pdf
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
- Group encryption uses browser Web Crypto. Follow [Phone encryption over Wi-Fi](#phone-encryption-over-wi-fi) to start the HTTPS server, then enter the same passphrase on the sending and receiving devices.
- For the encryption grading check, set `$env:RELAY_DEMO_CIPHERTEXT = '1'` before starting Uvicorn. The **server terminal** then prints a short ciphertext preview for encrypted test messages. The `/metrics` page and API still expose only the byte count. Remove the setting with `Remove-Item Env:RELAY_DEMO_CIPHERTEXT` after the demo.
- Chat history and the outgoing queue are kept separately per client ID in this browser. Client IDs are demo labels, not authenticated accounts. Older browser-wide histories are not imported because they can contain data from multiple IDs. An exported log can contain decrypted text when the passphrase is present and correct; share that file accordingly.

### Phone encryption over Wi-Fi

Phone browsers require a trusted HTTPS connection for Web Crypto. The laptop browser can use the secure `localhost` exception. For a local demo, use a certificate the phones already trust for the host address, or create a temporary certificate with these commands. Replace `172.20.10.6` with the Wi-Fi IPv4 address from `ipconfig` on the **laptop that will run the server**.

```powershell
python -m pip install cryptography
python scripts/create_lan_tls.py --ip 172.20.10.6 --out .relay-tls/next
.\.venv\Scripts\python.exe -m uvicorn server.main:app --host 172.20.10.6 --port 8443 --ssl-certfile .relay-tls/next/server-cert.pem --ssl-keyfile .relay-tls/next/server-key.pem
```

1. Transfer only `.relay-tls/next/relay-demo-ca.cer` to the team phones through a trusted channel. The script prints the certificate fingerprint. Keep `server-key.pem` on the host laptop. The CA signing key is never written to disk.
2. Each phone owner installs the certificate. On Android, search Settings for **Install a certificate** and choose **CA certificate**. On iPhone, install the downloaded profile, then enable the Relay Demo CA in **Settings > General > About > Certificate Trust Settings**. [Apple's certificate trust instructions](https://support.apple.com/en-us/102390).
3. On the same Wi-Fi, open `https://172.20.10.6:8443/` using the host's actual IP address. Continue once the browser opens the page with a trusted certificate. Use this HTTPS address as the **Server address** in Relay. Connect, enable **Encrypt messages**, and enter the same passphrase on each device. Recreate the demo group if this is a newly started server.
4. After the demo, remove the Relay Demo CA from the phones through Settings. The generated certificates expire after seven days. If the host IP changes, use `--out .relay-tls/next` (or another new folder) to create new certificates and pass the matching server files when starting Uvicorn.

### Verification and report

Run these from the project root with the virtual environment active.

```powershell
# Tests (each ends with a "passed" line)
python -m tests.test_server_core          # starts a local server and checks routing, special characters, metrics
python -m tests.test_protocols            # Protocol A/B codecs, ACKs, receipts, deduplication, offline queue
python -m tests.test_groups               # group chat: 3+ members, offline catch-up, isolation
python -m tests.test_protocol_b_interop   # browser (JS) and server (Python) Protocol B agree; needs Node.js

# Benchmarks (each starts its own local server unless you pass --url / --server)
python -m tests.benchmark_protocols       # compares the two wire formats
python -m tests.bench_protocols           # codec size and speed, latency, loss and duplicates
python tests/perf_test.py --local         # latency, scalability and encrypted vs plain; see its header for real Wi-Fi runs
```

With the local server running, Node.js 22 or newer can also run `node tests/browser_protocol_check.cjs http://127.0.0.1:8000`. This uses the same codec and encryption code as the web client. Before grading, repeat the full run with the actual phones and network, including airplane mode and encrypted group delivery.

[Three-page design document](docs/design-document.pdf) · [Editable design notes](docs/design-document.md)
