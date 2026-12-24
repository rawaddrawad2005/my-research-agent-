# Headless Runbook — Autonomous Web Research Agent & Mission Control

Operational specification for unattended execution, programmatic enforcement hooks, fallback ladders, resource ceilings, and cloud deployment.

---

## 1. Unattended Headless Execution (CLI)

```powershell
# Auto-routed research (deterministic exit code: 0 = success, 1 = failure)
python cli.py "Compare FastAPI and Django performance" --provider gemini --mode auto --max-steps 8

# Creative storytelling (auto-detects hikaye; web tools hard-blocked by PreToolUse hook)
python cli.py "Write a sci-fi story set in Istanbul" --provider gemini --mode auto

# List persisted SQLite + Markdown artifacts
python cli.py --list-reports
```

---

## 2. Hard Ceilings, Timeouts & Resource Limits

| Control | Environment Variable / Constant | Default | Hard Bound | Action on Breach |
|---|---|---|---|---|
| Max agent turns | `AGENT_MAX_STEPS` | `8` | Clamped `1..20` | `max_steps_guard` forces tool-free synthesis & logs `guardrails_blocked` |
| LLM request timeout | `OLLAMA_TIMEOUT` | `120 s` | Per call | Returns instructive `LLMError`; prevents hung worker threads |
| Web fetch timeout | `WEB_TIMEOUT` | `12 s` | Per hop | Aborts request; returns structured `{"error": ...}` to LLM |
| Redirect hops | `fetch_webpage` | `4` | Fixed | Each redirect target re-validated by SSRF guard |
| Fetch payload cap | `MAX_FETCH_BYTES` | `1.5 MB` | Fixed | Stream terminates cleanly before OOM |
| Context return caps | `max_chars` / `raw_output` | `5500` / `2800` | `500..12000` | Truncates cleanly to valid JSON/text |
| Context window | `OLLAMA_NUM_CTX` | `8192` | Configurable | Passed to local Ollama chat options |
| Depth threshold | `AGENT_MIN_ANSWER_CHARS` | `550` | Configurable | `stop_gate.py` returns exit code `2` to trigger deepening pass |
| Hook timeout | `HookRunner.timeout` | `5.0 s` | Per hook | Timeout fails closed as exit code `2` block |

---

## 3. Programmatic Hook Policy (`hooks/`)

Standalone subprocess scripts invoked by `agent/hooks.py` (`HookRunner`):

| Hook Script | Trigger Point | Exit `0` | Exit `2` (Hard Block) |
|---|---|---|---|
| `hooks/pre_tool_use.py` | Before **every** tool execution | `{"decision": "allow"}` | Blocks tool call & returns instructive `stderr` message to LLM (SSRF / non-http(s) / `localhost` / private IP / empty `save_report` / web tools in `hikaye` mode) |
| `hooks/stop_gate.py` | Before finalizing non-followup drafts | `{"decision": "pass"}` | Rejects empty or shallow drafts (`< 550` chars) and triggers `STATE_SYNTHESIZING` deepening pass (`mode="deepen"`) |

All hook executions and blocks are tracked in `telemetry_json` (`hooks_executed`, `hook_blocks`, `guardrails_blocked`, `failures`).

---

## 4. Fallback & Recovery Policies

1. **Web Search 5-Tier Ladder (`agent/tools.py`):**  
   `DuckDuckGo HTML` → `DuckDuckGo Lite` → `Gemini Google Search Grounding` (if key configured, zero CAPTCHA) → `Google News RSS` (no API key) → `Wikipedia API (tr → en)`.  
   *Policy:* Bot verification challenges are **never** bypassed.
2. **Tool-Calling Protocol Fallback (`agent/core.py`):**  
   Native provider `tool_calls` → on HTTP 400 `does not support tools` / `tool_use_failed`, auto-rewrites system prompt to ReAct JSON mode (`parse_react_tool_call`).
3. **Cloud Model Drift Fallback (`agent/llm_providers.py`):**  
   On Gemini HTTP 404 (`no longer available` / `not found`), retries once automatically against `gemini-3.5-flash-lite`. `/api/health` caches live model discovery for `300 s`.
4. **Write Idempotency (`agent/core.py` / `agent/storage.py`):**  
   Deduplicates URLs via `seen_urls` and guards auto-save with `saved_report is None`.

---

## 5. Critical Path & Token Budget Notes

- Representative 3-turn cloud run critical path: **~6.9 s** (`~71%` LLM turns, `~28%` external tool I/O, `<1%` local FSM/SQLite/SSE).
- Non-blocking parallel branch: `MachineEventHub` global SSE broadcast (`/api/machine/stream`) and cached `/api/health` discovery keep `0 ms` overhead on UI responsiveness.
- Token optimization: creative mode strips tool schemas (`tools=None`), HTML stripper removes 9 noise tags, and `stop_gate.py` invokes deepening only when needed.

---

## 6. Cloud Production Operations (`render.yaml`)

- **Start command:** `python -m uvicorn web.server:create_app --factory --host 0.0.0.0 --port $PORT`
- **Health probe:** `GET /healthz` → `200 {"ok": true}` (zero Ollama timeout)
- **Live host telemetry:** `GET /api/machine` (uptime, active runs, CPU count, DB KB, last FSM state)
- **Required cloud env vars:** `DEFAULT_PROVIDER=gemini`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `GEMINI_API_KEY` (optional: `GROQ_API_KEY`)
- **Secret rotation:** Update env vars in Render dashboard (or local `data/settings.json` via UI); `.gitignore` prevents `.env`, `data/`, `reports/`, and `*.pptx` from ever being committed.
- **Verification suite:** `python -m compileall -q agent web hooks cli.py run_web.py tests` and `python -m unittest discover -s tests -v` (`20/20 OK`).
