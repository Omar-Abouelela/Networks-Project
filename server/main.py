"""Entry point for the CSEN 503 Real-Time Messaging Server."""

from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import FileResponse

app = FastAPI(title="CSEN 503 Messaging Server")

CLIENT_DIR = Path(__file__).resolve().parent.parent / "client"


@app.get("/")
async def serve_client() -> FileResponse:
    """Serve the mobile-friendly web client."""
    return FileResponse(CLIENT_DIR / "index.html")
