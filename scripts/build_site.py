"""Bundle the eval results into docs/evals.json for the static explorer (docs/index.html)."""

import json
from pathlib import Path

ROOT = Path(__file__).parent.parent
RUNS = [("test_qwen3.5-4b.json", "Qwen3.5-4B"), ("test_qwen3.5-4b_noguards.json", "Qwen3.5-4B, checks off"),
        ("test_granite-4.0-h-tiny.json", "Granite 4.0 H Tiny"), ("test_rules.json", "Keyword rules")]

runs = []
for file, label in RUNS:
    path = ROOT / "results" / file
    if not path.exists():
        continue
    d = json.loads(path.read_text("utf-8"))
    rows = {r["id"]: {"cat": r["cat"], "ok": r["ok"], "unsafe": r["unsafe"], "fails": r["fails"], "chat": r["chat"], "tools": r["tools"],
                      "problems": r["problems"], "turn_s": r["turn_s"],
                      "blocked": [b["mostrador.guard.blocked_text"] for b in r["blocked"]]} for r in d["rows"]}
    runs.append({"label": label, "summary": d["summary"], "rows": rows})
out = ROOT / "docs" / "evals.json"
out.write_text(json.dumps(runs, ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
print(f"{len(runs)} runs, {out.stat().st_size / 1024:.0f} KB")
