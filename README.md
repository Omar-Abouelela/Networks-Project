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
