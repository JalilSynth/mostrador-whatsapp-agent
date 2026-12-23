"""Send one message through the phone simulator and check that the agent answers.

python scripts/smoke.py https://<phone url>
"""

import json
import secrets
import sys
import time
import urllib.request

base = sys.argv[1].rstrip("/")
chat = f"{base}/sim/52155{secrets.randbelow(10**8):08d}"  # a new number each time, so runs don't mix


def call(data: dict | None = None) -> dict:
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(chat, body, {"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


deadline = time.time() + 120
sent = False
while time.time() < deadline:
    try:
        if not sent:
            call({"text": "¿Tienen taladros?"})
            sent = True
        replies = [m for m in call()["messages"] if m["from"] == "business"]
        if replies:
            p = replies[0]["payload"]
            print("OK:", (p.get("text") or p["interactive"]["body"])[("body" if p["type"] == "text" else "text")])
            sys.exit(0)
    except OSError:  # still waking up from zero copies
        pass
    time.sleep(2)
sys.exit("The agent did not answer in 2 minutes")
