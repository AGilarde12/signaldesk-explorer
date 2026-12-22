"""Thin wrapper around the local Claude Code CLI (same pattern as forge). Cached by key. Returns parsed JSON or None."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from common import RAW, save

CLAUDE = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or str(Path.home() / ".local/bin/claude")
CACHE = RAW / "llm"
CACHE.mkdir(parents=True, exist_ok=True)
SYSTEM = ("You are a meticulous GTM researcher. Return only verifiable public facts, each with a source URL you actually "
          "opened or saw in search results. Never invent names, numbers, bills or dates. Output one JSON value only.")


def ask(key, prompt, model="sonnet", tools=("WebSearch", "WebFetch"), timeout=600, force=False, max_age_days=None):
    """max_age_days: re-ask when the cached answer is older (employment and current events go stale)."""
    import time
    if model != "sonnet":
        raise ValueError("This POC permits only Sonnet via claude -p")
    path = CACHE / f"{key}.json"
    fresh = max_age_days is None or (path.exists() and time.time() - path.stat().st_mtime < max_age_days * 86400)
    if path.exists() and not force and fresh:
        _log(key, "cache", 0, True)
        return json.loads(path.read_text())
    args = [CLAUDE, "-p", prompt, "--output-format", "json", "--model", model, "--system-prompt", SYSTEM]
    if tools:
        args += ["--allowedTools", *tools]
    else:
        args += ["--tools=", "--strict-mcp-config"]  # no tools at all: the model only reads the prompt and writes
    t0, out = time.time(), {}
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        out = json.loads(p.stdout)
        if out.get("is_error"):
            raise RuntimeError(out.get("result", "Claude CLI failed"))
        res = out["result"].strip()
        res = re.sub(r"^```(?:json)?|```$", "", res, flags=re.M).strip()
        a = min([i for i in (res.find("{"), res.find("[")) if i >= 0])
        data, _ = json.JSONDecoder().raw_decode(res[a:])  # first JSON value; tolerates trailing prose
    except Exception as e:
        print(f"[llm] {key} failed: {type(e).__name__}: {str(e)[:200]}")
        _log(key, "call", time.time() - t0, False, out, tools)
        return None
    _log(key, "call", time.time() - t0, True, out, tools)
    save(path, data)
    return data


def _log(key, kind, secs, ok, out=None, tools=None):
    """One line per LLM use: cache hit or call, duration, success, and the CLI's own cost/usage numbers when present."""
    out = out or {}
    rec = {"at": __import__("datetime").datetime.now().isoformat(timespec="seconds"), "key": key, "kind": kind, "secs": round(secs, 1), "ok": ok,
           "web": bool(tools), "cost_usd": out.get("total_cost_usd"), "turns": out.get("num_turns"),
           "in_tok": (out.get("usage") or {}).get("input_tokens"), "out_tok": (out.get("usage") or {}).get("output_tokens")}
    with open(RAW / "llm_calls.jsonl", "a") as fh:
        fh.write(json.dumps(rec) + "\n")
