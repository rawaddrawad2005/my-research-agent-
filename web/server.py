"""Starlette tabanli SSE destekli coklu saglayicili Web Arastirma Ajani sunucusu."""

from __future__ import annotations

import asyncio
import html
import json
import os
import platform
import queue
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from agent.config import (
    AUTO_EXAMPLE_PROMPTS,
    AgentConfig,
    PROVIDERS,
    RECOMMENDED_MODELS,
    RESEARCH_MODES,
    mask_api_key,
    save_runtime_settings,
)
from agent.core import WebResearchAgent
from agent.llm_providers import GeminiProvider, GroqProvider, OllamaProvider
from agent.ollama_client import OllamaClient
from agent.storage import ResearchStorage

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _safe_download_stem(title: str) -> str:
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (title or "rapor").translate(tr_map)).strip("_")
    return cleaned[:60] or "rapor"


def _render_inline_md_html(text: str) -> str:
    escaped = html.escape(text, quote=True)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)

    def _link_repl(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        if url.startswith(("http://", "https://")):
            return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label}</a>'
        return label

    escaped = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link_repl, escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", escaped)
    return escaped


def markdown_to_standalone_html(title: str, content_md: str, meta: str = "") -> str:
    """Bagimsiz indirilebilir, guvenli HTML rapor sayfasi uretir."""
    lines = (content_md or "").splitlines()
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []
    in_ul = False
    in_ol = False
    in_table = False
    table_rows: list[list[str]] = []

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def flush_table() -> None:
        nonlocal in_table, table_rows
        if not in_table or not table_rows:
            in_table = False
            table_rows = []
            return
        out.append('<div class="table-wrap"><table>')
        header = table_rows[0]
        out.append("<thead><tr>" + "".join(f"<th>{_render_inline_md_html(c)}</th>" for c in header) + "</tr></thead>")
        body_rows = table_rows[1:]
        if body_rows and all(re.fullmatch(r":?-+:?", c.strip()) for c in body_rows[0]):
            body_rows = body_rows[1:]
        if body_rows:
            out.append("<tbody>")
            for row in body_rows:
                out.append("<tr>" + "".join(f"<td>{_render_inline_md_html(c)}</td>" for c in row) + "</tr>")
            out.append("</tbody>")
        out.append("</table></div>")
        in_table = False
        table_rows = []

    for raw in lines:
        line = raw.rstrip("\r")
        stripped = line.strip()

        if stripped.startswith("```"):
            close_lists()
            flush_table()
            if not in_code:
                in_code = True
                code_buf = []
            else:
                out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
                in_code = False
            continue

        if in_code:
            code_buf.append(line)
            continue

        if stripped.startswith("|") and stripped.endswith("|") and "|" in stripped[1:-1]:
            close_lists()
            in_table = True
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            table_rows.append(cells)
            continue
        elif in_table:
            flush_table()

        if not stripped:
            close_lists()
            continue

        if re.fullmatch(r"-{3,}|\*{3,}", stripped):
            close_lists()
            out.append("<hr>")
            continue

        h_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if h_match:
            close_lists()
            level = len(h_match.group(1))
            out.append(f"<h{level}>{_render_inline_md_html(h_match.group(2))}</h{level}>")
            continue

        if stripped.startswith("> "):
            close_lists()
            out.append(f"<blockquote>{_render_inline_md_html(stripped[2:])}</blockquote>")
            continue

        ul_match = re.match(r"^[-*]\s+(.+)$", stripped)
        if ul_match:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_render_inline_md_html(ul_match.group(1))}</li>")
            continue

        ol_match = re.match(r"^\d+\.\s+(.+)$", stripped)
        if ol_match:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{_render_inline_md_html(ol_match.group(1))}</li>")
            continue

        close_lists()
        out.append(f"<p>{_render_inline_md_html(stripped)}</p>")

    close_lists()
    flush_table()
    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")

    safe_title = html.escape(title or "Araştırma Raporu")
    safe_meta = html.escape(meta)
    body_html = "\n".join(out)
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{safe_title}</title>
<style>
  body {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; background: #0f141c; color: #e6edf3; line-height: 1.65; margin: 0; padding: 32px 16px; }}
  main {{ max-width: 860px; margin: 0 auto; background: #161d27; border: 1px solid #263142; border-radius: 14px; padding: 36px 40px; }}
  .meta {{ color: #8b9bb4; font-size: 0.9rem; margin-bottom: 24px; border-bottom: 1px solid #263142; padding-bottom: 12px; }}
  h1 {{ font-size: 1.85rem; margin-top: 0; color: #f4f7fb; }}
  h2 {{ font-size: 1.35rem; margin-top: 28px; color: #93c5fd; border-bottom: 1px solid #263142; padding-bottom: 6px; }}
  h3 {{ font-size: 1.1rem; margin-top: 20px; color: #e2e8f0; }}
  a {{ color: #60a5fa; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  code {{ background: #0f141c; padding: 2px 6px; border-radius: 5px; font-size: 0.92em; }}
  pre {{ background: #0b0f16; border: 1px solid #263142; border-radius: 10px; padding: 14px; overflow-x: auto; }}
  blockquote {{ border-left: 3px solid #3b82f6; margin: 16px 0; padding: 8px 16px; color: #cbd5e1; background: rgba(59,130,246,0.08); border-radius: 0 8px 8px 0; }}
  .table-wrap {{ overflow-x: auto; margin: 18px 0; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.94rem; }}
  th, td {{ border: 1px solid #2d3b50; padding: 9px 12px; text-align: left; }}
  th {{ background: #1e293b; color: #f1f5f9; }}
  hr {{ border: 0; border-top: 1px solid #263142; margin: 24px 0; }}
  @media print {{ body {{ background: #fff; color: #111; }} main {{ border: none; background: #fff; padding: 0; }} a {{ color: #1d4ed8; }} th {{ background: #f1f5f9; color: #111; }} }}
</style>
</head>
<body>
<main>
  <div class="meta">{safe_meta}</div>
  {body_html}
</main>
</body>
</html>"""


def _settings_response(cfg: AgentConfig) -> dict[str, Any]:
    return {
        "default_provider": cfg.default_provider,
        "ollama_base_url": cfg.ollama_base_url,
        "ollama_model": cfg.default_model,
        "gemini": {
            "configured": bool(cfg.gemini_api_key),
            "masked_key": mask_api_key(cfg.gemini_api_key),
            "model": cfg.gemini_model,
        },
        "groq": {
            "configured": bool(cfg.groq_api_key),
            "masked_key": mask_api_key(cfg.groq_api_key),
            "model": cfg.groq_model,
        },
    }


class MachineEventHub:
    """Farkli tarayici sekmeleri (Agent UI -> Mission Control) arasinda canli SSE yayin merkezi."""

    def __init__(self, max_events: int = 400) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self._max_events = max_events
        self._snapshot: dict[str, Any] = {
            "run_id": None,
            "query": "",
            "mode": "genel",
            "provider": "ollama",
            "model": "",
            "status": "IDLE",
            "started_at": None,
            "report_id": None,
            "events": [],
        }

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def start_run(self, run_id: str, query: str, mode: str, provider: str, model: str) -> None:
        now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        start_ev = {
            "type": "run_started",
            "run_id": run_id,
            "query": query,
            "mode": mode,
            "provider": provider,
            "model": model,
            "started_at": now_iso,
        }
        with self._lock:
            self._snapshot = {
                "run_id": run_id,
                "query": query,
                "mode": mode,
                "provider": provider,
                "model": model,
                "status": "RUNNING",
                "started_at": now_iso,
                "report_id": None,
                "events": [start_ev],
            }
            targets = list(self._subscribers)
        for q in targets:
            try:
                q.put_nowait(start_ev)
            except queue.Full:
                pass

    def publish(self, event: dict[str, Any]) -> None:
        etype = event.get("type")
        with self._lock:
            events = self._snapshot["events"]
            if len(events) < self._max_events:
                events.append(event)
            else:
                events.pop(0)
                events.append(event)
            if etype == "state_change":
                self._snapshot["status"] = event.get("to_state") or self._snapshot["status"]
            elif etype == "saved" and isinstance(event.get("report"), dict):
                self._snapshot["report_id"] = event["report"].get("id")
            elif etype == "done":
                self._snapshot["status"] = "COMPLETED"
            elif etype == "cancelled":
                self._snapshot["status"] = "CANCELLED"
            elif etype == "error":
                self._snapshot["status"] = "ERROR"
            targets = list(self._subscribers)
        for q in targets:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._snapshot,
                "events": list(self._snapshot["events"]),
            }


def create_app(
    config: AgentConfig | None = None,
    storage: ResearchStorage | None = None,
    agent: WebResearchAgent | None = None,
) -> Starlette:
    """Starlette uygulamasini olusturur."""
    cfg = config or AgentConfig()
    cfg.ensure_dirs()
    cfg.apply_saved_settings()
    store = storage or ResearchStorage(cfg.db_path, cfg.reports_dir)
    research_agent = agent or WebResearchAgent(cfg, store)

    active_runs: dict[str, threading.Event] = {}
    runs_lock = threading.Lock()
    server_started_at = time.time()
    hub = MachineEventHub()
    gemini_cache: dict[str, Any] = {"key": "", "expires": 0.0, "status": None}
    machine_stats: dict[str, Any] = {
        "completed_runs": 0,
        "last_state": {
            "state": "IDLE",
            "provider": cfg.default_provider,
            "model": cfg.default_model_for(cfg.default_provider),
            "reason": "Sistem hazır, araştırma bekleniyor",
            "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        },
    }

    async def index(_request: Request) -> Response:
        return FileResponse(STATIC_DIR / "index.html")

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    async def mission_control(_request: Request) -> Response:
        return FileResponse(STATIC_DIR / "mission_control.html")

    async def machine_latest(_request: Request) -> JSONResponse:
        return JSONResponse(hub.get_snapshot())

    async def machine_stream(request: Request) -> Response:
        sub_q = hub.subscribe()

        async def sse_gen():
            try:
                snap = hub.get_snapshot()
                yield f"data: {json.dumps({'type': 'snapshot', 'snapshot': snap}, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.to_thread(sub_q.get, True, 0.5)
                    except queue.Empty:
                        yield ": keep-alive\n\n"
                        continue
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            finally:
                hub.unsubscribe(sub_q)

        return StreamingResponse(
            sse_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def machine_status(_request: Request) -> JSONResponse:
        reports_count = await asyncio.to_thread(lambda: len(store.list_reports(limit=200)))
        db_size_kb = 0.0
        try:
            if cfg.db_path.is_file():
                db_size_kb = round(cfg.db_path.stat().st_size / 1024.0, 1)
        except OSError:
            db_size_kb = 0.0

        with runs_lock:
            active_count = len(active_runs)
            completed_count = int(machine_stats["completed_runs"])
            last_state = dict(machine_stats["last_state"])

        return JSONResponse(
            {
                "uptime_seconds": int(time.time() - server_started_at),
                "active_runs": active_count,
                "completed_runs": completed_count,
                "saved_reports": reports_count,
                "db_size_kb": db_size_kb,
                "python_version": platform.python_version(),
                "os": f"{platform.system()} {platform.release()}",
                "cpu_count": os.cpu_count() or 1,
                "default_provider": cfg.default_provider,
                "default_model": cfg.default_model_for(cfg.default_provider),
                "last_state": last_state,
            }
        )

    async def health(_request: Request) -> JSONResponse:
        is_cloud = bool(os.getenv("RENDER"))
        if is_cloud and cfg.ollama_base_url.startswith(("http://127.0.0.1", "http://localhost")):
            ollama_status = {
                "ok": False,
                "provider": "ollama",
                "configured": False,
                "masked_key": "",
                "base_url": cfg.ollama_base_url,
                "models": [],
                "details": [],
                "error": "Bulut sunucusunda yerel Ollama bulunmaz. Google Gemini veya Groq API kullanın.",
            }
        else:
            ollama_status = await asyncio.to_thread(research_agent.ollama.check_health)
        if cfg.gemini_api_key:
            now_t = time.time()
            if (
                gemini_cache["key"] == cfg.gemini_api_key
                and gemini_cache["expires"] > now_t
                and gemini_cache["status"] is not None
            ):
                gemini_status = gemini_cache["status"]
            else:
                base_status = GeminiProvider(cfg.gemini_api_key, cfg.gemini_base_url).check_health(verify_remote=False)
                remote = await asyncio.to_thread(
                    GeminiProvider(cfg.gemini_api_key, cfg.gemini_base_url, timeout=5).check_health,
                    True,
                )
                # Gecici ag hatalarinda /api/health'i kirmadan onerilen listeyle devam et
                if remote.get("ok"):
                    gemini_status = remote
                elif "doğrulanamadı" in str(remote.get("error") or "").lower():
                    gemini_status = remote
                else:
                    gemini_status = base_status
                gemini_cache["key"] = cfg.gemini_api_key
                gemini_cache["expires"] = now_t + 300.0
                gemini_cache["status"] = gemini_status
        else:
            gemini_status = GeminiProvider(cfg.gemini_api_key, cfg.gemini_base_url).check_health(verify_remote=False)
        groq_status = GroqProvider(cfg.groq_api_key, cfg.groq_base_url).check_health(verify_remote=False)
        return JSONResponse(
            {
                "is_cloud": is_cloud,
                "ollama": ollama_status,
                "gemini": gemini_status,
                "groq": groq_status,
                "providers": list(PROVIDERS.values()),
                "default_provider": cfg.default_provider,
                "default_model": cfg.default_model_for(cfg.default_provider),
                "max_steps": cfg.max_steps,
                "recommended_models": RECOMMENDED_MODELS,
                "settings": _settings_response(cfg),
            }
        )

    async def get_settings(_request: Request) -> JSONResponse:
        return JSONResponse({"settings": _settings_response(cfg), "providers": list(PROVIDERS.values())})

    async def update_settings(request: Request) -> JSONResponse:
        try:
            body: dict[str, Any] = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Geçersiz JSON isteği."}, status_code=400)

        updates: dict[str, Any] = {}

        if "default_provider" in body:
            dp = str(body.get("default_provider") or "").strip().lower()
            if dp not in PROVIDERS:
                return JSONResponse({"error": f"Geçersiz sağlayıcı: {dp}"}, status_code=400)
            cfg.default_provider = dp
            updates["default_provider"] = dp

        if "ollama_base_url" in body:
            url = str(body.get("ollama_base_url") or "").strip().rstrip("/")
            if url:
                cfg.ollama_base_url = url
                research_agent.ollama.base_url = url
                updates["ollama_base_url"] = url

        if body.get("clear_gemini_key"):
            cfg.gemini_api_key = ""
            updates["gemini_api_key"] = None
        elif isinstance(body.get("gemini_api_key"), str) and body["gemini_api_key"].strip():
            cfg.gemini_api_key = body["gemini_api_key"].strip()
            updates["gemini_api_key"] = cfg.gemini_api_key

        if isinstance(body.get("gemini_model"), str) and body["gemini_model"].strip():
            cfg.gemini_model = body["gemini_model"].strip()
            updates["gemini_model"] = cfg.gemini_model

        if body.get("clear_groq_key"):
            cfg.groq_api_key = ""
            updates["groq_api_key"] = None
        elif isinstance(body.get("groq_api_key"), str) and body["groq_api_key"].strip():
            cfg.groq_api_key = body["groq_api_key"].strip()
            updates["groq_api_key"] = cfg.groq_api_key

        if isinstance(body.get("groq_model"), str) and body["groq_model"].strip():
            cfg.groq_model = body["groq_model"].strip()
            updates["groq_model"] = cfg.groq_model

        if updates:
            await asyncio.to_thread(save_runtime_settings, cfg.data_dir, updates)

        return JSONResponse({"ok": True, "settings": _settings_response(cfg)})

    async def test_provider(request: Request) -> JSONResponse:
        try:
            body: dict[str, Any] = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Geçersiz JSON isteği."}, status_code=400)

        provider = str(body.get("provider") or "ollama").strip().lower()
        temp_key = str(body.get("api_key") or "").strip()

        if provider == "gemini":
            key_to_use = temp_key or cfg.gemini_api_key
            res = await asyncio.to_thread(
                GeminiProvider(key_to_use, cfg.gemini_base_url).check_health,
                True,
            )
            return JSONResponse(res)

        if provider == "groq":
            key_to_use = temp_key or cfg.groq_api_key
            res = await asyncio.to_thread(
                GroqProvider(key_to_use, cfg.groq_base_url).check_health,
                True,
            )
            return JSONResponse(res)

        if provider == "ollama":
            url_to_use = str(body.get("base_url") or cfg.ollama_base_url).strip().rstrip("/")
            res = await asyncio.to_thread(OllamaProvider(OllamaClient(url_to_use)).check_health, True)
            return JSONResponse(res)

        return JSONResponse({"ok": False, "error": f"Bilinmeyen sağlayıcı: {provider}"}, status_code=400)

    async def modes(_request: Request) -> JSONResponse:
        return JSONResponse({"modes": list(RESEARCH_MODES.values()), "example_prompts": AUTO_EXAMPLE_PROMPTS})

    async def list_reports(request: Request) -> JSONResponse:
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            limit = 50
        items = await asyncio.to_thread(store.list_reports, limit)
        return JSONResponse({"reports": items})

    async def get_report(request: Request) -> JSONResponse:
        report_id = request.path_params["report_id"]
        report = await asyncio.to_thread(store.get_report, report_id)
        if report is None:
            return JSONResponse({"error": "Rapor bulunamadı."}, status_code=404)
        return JSONResponse({"report": report})

    async def download_report(request: Request) -> Response:
        report_id = request.path_params["report_id"]
        fmt = (request.query_params.get("format") or "md").lower()
        report = await asyncio.to_thread(store.get_report, report_id)
        if report is None:
            return JSONResponse({"error": "Rapor bulunamadı."}, status_code=404)

        stem = _safe_download_stem(report["title"])
        if fmt == "html":
            mode_name = RESEARCH_MODES.get(report["mode"], {}).get("name", report["mode"])
            provider_name = PROVIDERS.get(report.get("provider", "ollama"), {}).get("name", report.get("provider", "ollama"))
            meta = f"Mod: {mode_name}  •  Sağlayıcı: {provider_name}  •  Model: {report['model']}  •  Tarih: {report['created_at']}"
            doc = markdown_to_standalone_html(report["title"], report["content_md"], meta=meta)
            return Response(
                content=doc.encode("utf-8"),
                media_type="text/html; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{stem}.html"'},
            )

        return Response(
            content=report["content_md"].encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{stem}.md"'},
        )

    async def delete_report(request: Request) -> JSONResponse:
        report_id = request.path_params["report_id"]
        deleted = await asyncio.to_thread(store.delete_report, report_id)
        if not deleted:
            return JSONResponse({"error": "Rapor bulunamadı."}, status_code=404)
        return JSONResponse({"ok": True, "id": report_id})

    async def stop_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        with runs_lock:
            cancel_event = active_runs.get(run_id)
        if cancel_event is None:
            return JSONResponse({"ok": False, "error": "Aktif çalışma bulunamadı."}, status_code=404)
        cancel_event.set()
        return JSONResponse({"ok": True, "run_id": run_id})

    async def stream_research(request: Request) -> Response:
        try:
            body: dict[str, Any] = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Geçersiz JSON isteği."}, status_code=400)

        query = str(body.get("query") or "").strip()
        if not query:
            return JSONResponse({"error": "Araştırma konusu boş olamaz."}, status_code=400)

        mode = str(body.get("mode") or "auto").strip().lower()
        provider = str(body.get("provider") or cfg.default_provider).strip().lower()
        model = str(body.get("model") or cfg.default_model_for(provider)).strip()
        session_id = str(body.get("session_id") or "").strip() or None
        raw_steps = body.get("max_steps")
        try:
            max_steps = int(raw_steps) if raw_steps is not None else cfg.max_steps
        except (TypeError, ValueError):
            max_steps = cfg.max_steps

        run_id = uuid.uuid4().hex[:12]
        cancel_event = threading.Event()
        with runs_lock:
            active_runs[run_id] = cancel_event

        event_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()

        def _on_agent_event(event: dict[str, Any]) -> None:
            etype = event.get("type")
            now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            if etype == "state_change":
                with runs_lock:
                    machine_stats["last_state"] = {
                        "state": event.get("to_state", "IDLE"),
                        "provider": provider,
                        "model": model,
                        "reason": event.get("reason", ""),
                        "updated_at": now_iso,
                    }
            elif etype == "done":
                with runs_lock:
                    machine_stats["completed_runs"] += 1
                    machine_stats["last_state"] = {
                        "state": "COMPLETED",
                        "provider": provider,
                        "model": model,
                        "reason": "Araştırma tamamlandı",
                        "updated_at": now_iso,
                    }
            elif etype in ("error", "cancelled"):
                with runs_lock:
                    machine_stats["last_state"] = {
                        "state": "ERROR" if etype == "error" else "CANCELLED",
                        "provider": provider,
                        "model": model,
                        "reason": event.get("message", ""),
                        "updated_at": now_iso,
                    }
            hub.publish(event)
            event_queue.put(event)

        def worker() -> None:
            try:
                hub.start_run(run_id, query, mode, provider, model)
                event_queue.put({"type": "run", "run_id": run_id})
                research_agent.run_research(
                    query=query,
                    mode=mode,
                    provider=provider,
                    model=model,
                    max_steps=max_steps,
                    session_id=session_id,
                    on_event=_on_agent_event,
                    cancel_event=cancel_event,
                    channel="web",
                )
            except Exception as exc:  # noqa: BLE001
                err_ev = {"type": "error", "message": f"Sunucu hatası: {exc}"}
                hub.publish(err_ev)
                event_queue.put(err_ev)
            finally:
                with runs_lock:
                    active_runs.pop(run_id, None)
                event_queue.put(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        async def sse_generator():
            try:
                while True:
                    if await request.is_disconnected():
                        cancel_event.set()
                        break
                    try:
                        event = await asyncio.to_thread(event_queue.get, True, 0.4)
                    except queue.Empty:
                        yield ": keep-alive\n\n"
                        continue
                    if event is None:
                        break
                    payload = json.dumps(event, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
            finally:
                cancel_event.set()

        return StreamingResponse(
            sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/healthz", healthz, methods=["GET"]),
        Route("/mission-control", mission_control, methods=["GET"]),
        Route("/api/health", health, methods=["GET"]),
        Route("/api/machine", machine_status, methods=["GET"]),
        Route("/api/machine/latest", machine_latest, methods=["GET"]),
        Route("/api/machine/stream", machine_stream, methods=["GET"]),
        Route("/api/settings", get_settings, methods=["GET"]),
        Route("/api/settings", update_settings, methods=["POST"]),
        Route("/api/providers/test", test_provider, methods=["POST"]),
        Route("/api/modes", modes, methods=["GET"]),
        Route("/api/research/stream", stream_research, methods=["POST"]),
        Route("/api/research/{run_id}/stop", stop_run, methods=["POST"]),
        Route("/api/reports", list_reports, methods=["GET"]),
        Route("/api/reports/{report_id}", get_report, methods=["GET"]),
        Route("/api/reports/{report_id}/download", download_report, methods=["GET"]),
        Route("/api/reports/{report_id}", delete_report, methods=["DELETE"]),
        Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]
    return Starlette(routes=routes)
