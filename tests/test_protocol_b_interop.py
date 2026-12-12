"""Cross-language check: client/protocol_b.js (browser) <-> protocols/protocol_b.py (server).

Run from the project root (needs Node.js; skipped if `node` is not installed):

    python -m tests.test_protocol_b_interop
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from protocols import ProtocolB

JS_PATH = Path(__file__).resolve().parent.parent / "client" / "protocol_b.js"
SPECIAL = 'line1\nline2\t"quotes"|{braces}|\\ \\n \\t مرحبا 😀 PB1|x|'

NODE_SCRIPT = """
const P = require(process.argv[1]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = {
  decoded: input.frames.map((f) => P.decode(f)),
  encoded: input.messages.map((m) => P.encode(m)),
  rejected: input.bad.map((f) => { try { P.decode(f); return false; } catch { return true; } }),
};
console.log(JSON.stringify(out));
"""

MESSAGES: list[dict[str, Any]] = [
    {"type": "chat", "id": "m1", "seq": 1, "to": "bob", "payload": SPECIAL, "client_ts": 1700000000000},
    {"type": "chat", "id": "id|with%odd chars", "seq": 7, "from": "al|ice", "to": "bob", "payload": "", "client_ts": 1700000000001},
    {"type": "chat", "id": "e1", "seq": 2, "to": "bob", "ciphertext": "QUJD+/==", "iv": "aXZpdml2aXZpdg==", "client_ts": 1700000000002},
    {"type": "group_chat", "id": "g1", "seq": 3, "group": "team", "payload": SPECIAL, "client_ts": 1700000000003},
    {"type": "ack", "id": "m1", "seq": 1, "delivered_live": True, "was_queued": True},
    {"type": "group_create", "group": "team", "members": ["a", "b", "c"]},
]
BAD_FRAMES = ["PB1|chat|x", "garbage", ProtocolB().encode(MESSAGES[0])[:-2], "PB1|chat|||||||abc|x"]


def main() -> None:
    if shutil.which("node") is None:
        print("SKIP  Node.js not found - cannot run the JS interop test")
        return
    py = ProtocolB()
    py_frames = [py.encode(m) for m in MESSAGES]
    payload = json.dumps({"frames": py_frames, "messages": MESSAGES, "bad": BAD_FRAMES})
    run = subprocess.run(
        ["node", "-e", NODE_SCRIPT, str(JS_PATH)],
        input=payload, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    if run.returncode != 0:
        raise RuntimeError(f"node failed: {run.stderr}")
    out = json.loads(run.stdout)

    for i, message in enumerate(MESSAGES):
        # Python-encoded frame decodes identically in JS and in Python.
        assert out["decoded"][i] == py.decode(py_frames[i]), f"JS decode differs for case {i}"
        # JS-encoded frame decodes in Python to the same message.
        assert py.decode(out["encoded"][i]) == py.decode(py_frames[i]), f"JS encode differs for case {i}"
        print(f"PASS  case {i}: {message['type']}")
    assert all(out["rejected"]), "JS must reject every malformed frame"
    print("PASS  malformed frames rejected by JS")
    print(f"\nJS and Python Protocol B codecs agree on {len(MESSAGES)} messages.")


if __name__ == "__main__":
    main()