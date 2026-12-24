"""Otonom Web Arastirma Ajani birim ve uctan uca entegrasyon testleri."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import requests
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agent.config import AgentConfig, detect_research_mode
from agent.core import WebResearchAgent
from agent.hooks import HookRunner
from agent.llm_providers import GeminiProvider, GroqProvider
from agent.ollama_client import OllamaClient, parse_react_tool_call
from agent.storage import ResearchStorage
from agent.tools import ToolRegistry, extract_readable_text, unwrap_ddg_url, validate_public_url
from web.server import create_app


class MockHTTPServer:
    """127.0.0.1 uzerinde calisan genel amacli sahte REST API sunucusu."""

    def __init__(self, handler: Callable[[str, str, dict[str, Any] | None, int], tuple[int, dict[str, Any]]]) -> None:
        self.handler = handler
        self.requests_log: list[tuple[str, str, dict[str, Any] | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                outer.requests_log.append(("GET", self.path, None))
                status, data = outer.handler("GET", self.path, None, len(outer.requests_log))
                self._send_json(status, data)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
                outer.requests_log.append(("POST", self.path, body))
                status, data = outer.handler("POST", self.path, body, len(outer.requests_log))
                self._send_json(status, data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "MockHTTPServer":
        self.thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class MockOllamaServer:
    """127.0.0.1 uzerinde calisan programlanabilir sahte Ollama sunucusu."""

    def __init__(self, chat_handler: Callable[[dict[str, Any], int], tuple[int, dict[str, Any]]]) -> None:
        self.chat_handler = chat_handler
        self.call_count = 0
        self.received_payloads: list[dict[str, Any]] = []
        self.models = ["qwen2.5:7b", "mock-no-tools:latest"]

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/api/tags":
                    self._send_json(
                        200,
                        {"models": [{"name": m, "size": 1000} for m in outer.models]},
                    )
                else:
                    self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                if self.path != "/api/chat":
                    self._send_json(404, {"error": "not found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                outer.received_payloads.append(body)
                outer.call_count += 1
                status, resp = outer.chat_handler(body, outer.call_count)
                self._send_json(status, resp)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "MockOllamaServer":
        self.thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class StubToolRegistry(ToolRegistry):
    """Gercek internete cikmadan belirlenimci sonuc donduren test arac kayit defteri."""

    def __init__(self, storage: ResearchStorage) -> None:
        super().__init__(storage=storage, web_timeout=5)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def web_search(self, query: str, max_results: int = 5) -> dict[str, Any]:
        self.calls.append(("web_search", {"query": query, "max_results": max_results}))
        return {
            "query": query,
            "engine": "stub_search",
            "results": [
                {
                    "title": "Ornek Makale",
                    "url": "https://example.org/ai-report",
                    "snippet": "Yapay zeka arastirmasi ozet bilgisi.",
                },
                {
                    "title": "Ikinci Kaynak",
                    "url": "https://example.com/benchmarks",
                    "snippet": "Karsilastirma ve performans sonuclari.",
                },
            ],
        }

    def fetch_webpage(self, url: str, max_chars: int = 5500) -> dict[str, Any]:
        self.calls.append(("fetch_webpage", {"url": url, "max_chars": max_chars}))
        return {
            "url": url,
            "title": "Ornek Makale Basligi",
            "content": "Bu sayfa detayli ve dogrulanmis teknik bulgular icerir.",
            "truncated": False,
        }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class WebResearchAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.config = AgentConfig(
            data_dir=self.tmp_path / "data",
            reports_dir=self.tmp_path / "reports",
            default_model="qwen2.5:7b",
            max_steps=6,
        )
        self.config.ensure_dirs()
        self.storage = ResearchStorage(self.config.db_path, self.config.reports_dir)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_storage_crud_and_markdown_export(self) -> None:
        saved = self.storage.save_report(
            title="Türkçe Araştırma Raporu",
            query="Türkçe test sorgusu",
            mode="urun",
            model="qwen2.5:7b",
            content_md="# Türkçe Araştırma Raporu\n\nİçerik ve özet.",
            sources=[{"title": "Kaynak 1", "url": "https://example.org/1"}],
            steps=[{"step": 1, "tool": "web_search", "ok": True, "summary": "1 sonuç"}],
        )
        self.assertTrue(Path(saved["file_path"]).is_file())
        self.assertIn("Türkçe Araştırma Raporu", Path(saved["file_path"]).read_text(encoding="utf-8"))

        items = self.storage.list_reports(limit=10)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], saved["id"])
        self.assertEqual(items[0]["source_count"], 1)

        loaded = self.storage.get_report(saved["id"])
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["mode"], "urun")
        self.assertEqual(loaded["sources"][0]["url"], "https://example.org/1")

        session = self.storage.save_session(
            session_id="sess123",
            title="Test Oturumu",
            mode="genel",
            model="qwen2.5:7b",
            messages=[{"role": "user", "content": "Merhaba"}, {"role": "assistant", "content": "Selam"}],
            report_id=saved["id"],
        )
        fetched_session = self.storage.get_session("sess123")
        self.assertIsNotNone(fetched_session)
        self.assertEqual(fetched_session["report_id"], session["report_id"])
        self.assertEqual(len(fetched_session["messages"]), 2)

        self.assertTrue(self.storage.delete_report(saved["id"]))
        self.assertIsNone(self.storage.get_report(saved["id"]))
        self.assertFalse(Path(saved["file_path"]).exists())
        self.assertFalse(self.storage.delete_report("nonexistent"))

    def test_tools_ssrf_and_html_parsing(self) -> None:
        # SSRF engelleme kontrolleri
        for blocked in (
            "http://127.0.0.1:8000/secret",
            "http://localhost/admin",
            "http://192.168.1.1/status",
            "file:///etc/passwd",
            "ftp://example.com/file",
        ):
            ok, reason = validate_public_url(blocked)
            self.assertFalse(ok, f"Engellenmesi gereken URL gecti: {blocked}")
            self.assertTrue(bool(reason))

        # DuckDuckGo uddg yonlendirme cozme
        wrapped = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Ftest%3Fa%3D1&rut=abc"
        self.assertEqual(unwrap_ddg_url(wrapped), "https://example.org/test?a=1")

        # HTML temizleme ve metin cikarma
        sample_html = """
        <html>
          <head><title>Test Sayfasi</title><script>var secret=1;</script></head>
          <body>
            <nav>Menu Baglantilari</nav>
            <main>
              <h1>Ana Baslik</h1>
              <p>""" + ("Gercek icerik cumlesi. " * 25) + """</p>
            </main>
            <footer>Telif Hakki 2026</footer>
          </body>
        </html>
        """
        extracted = extract_readable_text(sample_html, max_chars=2000)
        self.assertEqual(extracted["title"], "Test Sayfasi")
        self.assertIn("Ana Baslik", extracted["content"])
        self.assertIn("Gercek icerik cumlesi.", extracted["content"])
        self.assertNotIn("secret=1", extracted["content"])
        self.assertNotIn("Menu Baglantilari", extracted["content"])
        self.assertNotIn("Telif Hakki 2026", extracted["content"])

        # ReAct ayristirici
        parsed = parse_react_tool_call(
            'Düşünüyorum...\n```json\n{"tool": "web_search", "args": {"query": "python"}}\n```',
            allowed_tools={"web_search"},
        )
        self.assertEqual(parsed, ("web_search", {"query": "python"}))

    def test_agent_native_tool_loop(self) -> None:
        def handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "web_search", "arguments": {"query": "test konusu"}}}
                        ],
                    }
                }
            if step == 2:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "fetch_webpage",
                                    "arguments": {"url": "https://example.org/ai-report"},
                                }
                            }
                        ],
                    }
                }
            if step == 3:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "save_report",
                                    "arguments": {
                                        "title": "Test Konusu Raporu",
                                        "content_markdown": "# Test Konusu Raporu\n\nDoğrulanmış bulgular burada.",
                                    },
                                }
                            }
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# Test Konusu Raporu\n\nDoğrulanmış bulgular burada.",
                }
            }

        events: list[dict[str, Any]] = []
        with MockOllamaServer(handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            result = agent.run_research(
                query="Test konusu nedir?",
                mode="genel",
                model="qwen2.5:7b",
                on_event=events.append,
            )

        self.assertTrue(result["ok"])
        event_types = [e["type"] for e in events]
        self.assertIn("start", event_types)
        self.assertIn("tool_call", event_types)
        self.assertIn("tool_result", event_types)
        self.assertIn("saved", event_types)
        self.assertEqual(event_types[-1], "done")

        # Kaynaklar tekrar etmeden eklendi mi?
        urls = [s["url"] for s in result["sources"]]
        self.assertEqual(len(urls), len(set(urls)))
        self.assertIn("https://example.org/ai-report", urls)
        # Otomatik kaynakca bolumu eklendi mi?
        self.assertIn("## Kaynaklar", result["answer"])
        # SQLite'a tek rapor kaydedildi mi?
        self.assertEqual(len(self.storage.list_reports()), 1)

    def test_agent_react_fallback_when_tools_unsupported(self) -> None:
        def handler(body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1 and body.get("tools"):
                return 400, {"error": "mock-no-tools:latest does not support tools"}
            if step == 2:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": '```json\n{"tool": "web_search", "args": {"query": "react yedek testi"}}\n```',
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# ReAct Yedek Raporu\n\n" + ("Detaylı araştırma sonucu. " * 6),
                }
            }

        events: list[dict[str, Any]] = []
        with MockOllamaServer(handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            result = agent.run_research(
                query="ReAct fallback çalışıyor mu?",
                mode="genel",
                model="mock-no-tools:latest",
                on_event=events.append,
            )

        self.assertTrue(result["ok"])
        self.assertIn("fallback", [e["type"] for e in events])
        self.assertEqual(len(tools.calls), 1)
        self.assertEqual(tools.calls[0][0], "web_search")
        self.assertIn("ReAct Yedek Raporu", result["answer"])

    def test_agent_cancellation_and_max_steps(self) -> None:
        # 1) Iptal testi
        cancel = threading.Event()
        cancel.set()
        with MockOllamaServer(lambda _b, _s: (200, {"message": {"role": "assistant", "content": "x"}})) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            cancelled_res = agent.run_research("İptal testi", cancel_event=cancel)
        self.assertFalse(cancelled_res["ok"])
        self.assertTrue(cancelled_res.get("cancelled"))

        # 2) Maksimum adim son sentez testi
        def loop_handler(body: dict[str, Any], _step: int) -> tuple[int, dict[str, Any]]:
            if body.get("tools"):
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "web_search", "arguments": {"query": "sonsuz dongu"}}}
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# Sentezlenen Rapor\n\n" + ("Toplanan bulgular özetlendi. " * 6),
                }
            }

        with MockOllamaServer(loop_handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            res = agent.run_research("Adım sınırı testi", max_steps=2)

        self.assertTrue(res["ok"])
        self.assertIn("Sentezlenen Rapor", res["answer"])
        self.assertEqual(len(res["steps"]), 2)

    def test_web_server_endpoints_and_sse(self) -> None:
        def handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "web_search", "arguments": {"query": "web ui testi"}}}
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": (
                        "# Web Arayüzü Test Raporu\n\n"
                        "| Kriter | Sonuç |\n| --- | --- |\n| Hız | İyi |\n\n"
                        + ("Detaylı rapor metni. " * 6)
                    ),
                }
            }

        port = _find_free_port()
        with MockOllamaServer(handler) as mock:
            cfg = AgentConfig(
                ollama_base_url=mock.base_url,
                data_dir=self.tmp_path / "web_data",
                reports_dir=self.tmp_path / "web_reports",
                default_model="qwen2.5:7b",
            )
            cfg.ensure_dirs()
            store = ResearchStorage(cfg.db_path, cfg.reports_dir)
            tools = StubToolRegistry(store)
            agent = WebResearchAgent(cfg, store, OllamaClient(mock.base_url, timeout=10), tools)
            app = create_app(config=cfg, storage=store, agent=agent)

            uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            server = uvicorn.Server(uv_config)
            server_thread = threading.Thread(target=server.run, daemon=True)
            server_thread.start()

            base = f"http://127.0.0.1:{port}"
            try:
                for _ in range(40):
                    try:
                        if requests.get(f"{base}/api/modes", timeout=1).status_code == 200:
                            break
                    except requests.RequestException:
                        time.sleep(0.1)

                # Anasayfa ve statik dosyalar
                home = requests.get(f"{base}/", timeout=5)
                self.assertEqual(home.status_code, 200)
                self.assertIn("Araştırma Ajanı", home.text)

                health = requests.get(f"{base}/api/health", timeout=5).json()
                self.assertTrue(health["ollama"]["ok"])
                self.assertIn("qwen2.5:7b", health["ollama"]["models"])

                modes = requests.get(f"{base}/api/modes", timeout=5).json()
                self.assertEqual(len(modes["modes"]), 5)
                self.assertEqual(len(modes["example_prompts"]), 5)

                # SSE streaming arastirma
                stream_resp = requests.post(
                    f"{base}/api/research/stream",
                    json={"query": "SSE test konusu", "mode": "urun", "model": "qwen2.5:7b", "max_steps": 4},
                    stream=True,
                    timeout=15,
                )
                self.assertEqual(stream_resp.status_code, 200)
                sse_events = []
                for raw_line in stream_resp.iter_lines(decode_unicode=True):
                    if raw_line and raw_line.startswith("data: "):
                        sse_events.append(json.loads(raw_line[6:]))

                types = [e["type"] for e in sse_events]
                self.assertIn("run", types)
                self.assertIn("tool_call", types)
                self.assertIn("done", types)

                # Rapor listeleme ve indirme (md + html)
                reports_resp = requests.get(f"{base}/api/reports", timeout=5).json()
                self.assertEqual(len(reports_resp["reports"]), 1)
                report_id = reports_resp["reports"][0]["id"]

                md_dl = requests.get(f"{base}/api/reports/{report_id}/download?format=md", timeout=5)
                self.assertEqual(md_dl.status_code, 200)
                self.assertIn("Web Arayüzü Test Raporu", md_dl.text)

                html_dl = requests.get(f"{base}/api/reports/{report_id}/download?format=html", timeout=5)
                self.assertEqual(html_dl.status_code, 200)
                self.assertIn("<table>", html_dl.text)
                self.assertIn("Web Arayüzü Test Raporu", html_dl.text)

                # Silme
                del_resp = requests.delete(f"{base}/api/reports/{report_id}", timeout=5)
                self.assertEqual(del_resp.status_code, 200)
                self.assertEqual(len(requests.get(f"{base}/api/reports", timeout=5).json()["reports"]), 0)
            finally:
                server.should_exit = True
                server_thread.join(timeout=3)

    def test_cli_single_shot(self) -> None:
        def handler(_body: dict[str, Any], _step: int) -> tuple[int, dict[str, Any]]:
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# CLI Test Raporu\n\n" + ("Terminal modunda başarılı çalışma. " * 5),
                }
            }

        with MockOllamaServer(handler) as mock:
            env = os.environ.copy()
            env["DATA_DIR"] = str(self.tmp_path / "cli_data")
            env["REPORTS_DIR"] = str(self.tmp_path / "cli_reports")
            env["PYTHONIOENCODING"] = "utf-8"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(PROJECT_ROOT / "cli.py"),
                    "CLI test konusu",
                    "--mode",
                    "genel",
                    "--ollama-url",
                    mock.base_url,
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )

        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("CLI Test Raporu", proc.stdout)
        self.assertIn("Rapor dosyası:", proc.stdout)

    def test_gemini_provider_native_tool_loop(self) -> None:
        def gemini_handler(_method: str, path: str, body: dict[str, Any] | None, step: int) -> tuple[int, dict[str, Any]]:
            if path.startswith("/v1beta/models?"):
                return 200, {"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]}
            if step == 1:
                return 200, {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "functionCall": {"name": "web_search", "args": {"query": "gemini testi"}},
                                        "thoughtSignature": "sig-abc-123",
                                    }
                                ]
                            }
                        }
                    ]
                }
            # 2. adimda thoughtSignature ve functionResponse korunmus mu dogrula
            contents = (body or {}).get("contents") or []
            saw_sig = any(
                part.get("thoughtSignature") == "sig-abc-123"
                for c in contents
                if c.get("role") == "model"
                for part in c.get("parts") or []
            )
            saw_fn_resp = any(
                "functionResponse" in part
                for c in contents
                if c.get("role") == "user"
                for part in c.get("parts") or []
            )
            self.assertTrue(saw_sig, "Gemini thoughtSignature korunmadi!")
            self.assertTrue(saw_fn_resp, "Gemini functionResponse gonderilmedi!")
            return 200, {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "# Gemini Raporu\n\n" + ("Çok kaliteli doğrulanmış analiz. " * 5)}
                            ]
                        }
                    }
                ]
            }

        with MockHTTPServer(gemini_handler) as mock:
            cfg = AgentConfig(
                data_dir=self.tmp_path / "g_data",
                reports_dir=self.tmp_path / "g_reports",
                default_provider="gemini",
                gemini_api_key="AIzaTestKey1234567890",
                gemini_base_url=mock.base_url,
                gemini_model="gemini-2.5-flash",
            )
            cfg.ensure_dirs()
            store = ResearchStorage(cfg.db_path, cfg.reports_dir)
            tools = StubToolRegistry(store)
            agent = WebResearchAgent(cfg, store, tool_registry=tools)
            res = agent.run_research("Gemini test sorgusu", provider="gemini", model="gemini-2.5-flash")

        self.assertTrue(res["ok"])
        self.assertEqual(res["provider"], "gemini")
        self.assertIn("Gemini Raporu", res["answer"])
        self.assertEqual(len(tools.calls), 1)
        self.assertEqual(store.list_reports()[0]["provider"], "gemini")

    def test_groq_provider_native_tool_loop_and_react_fallback(self) -> None:
        # 1) Native Groq tool_calls + tool_call_id dogrulamasi
        def groq_native_handler(_method: str, _path: str, body: dict[str, Any] | None, step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_groq_99",
                                        "type": "function",
                                        "function": {
                                            "name": "web_search",
                                            "arguments": json.dumps({"query": "groq testi"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            msgs = (body or {}).get("messages") or []
            self.assertTrue(
                any(m.get("role") == "tool" and m.get("tool_call_id") == "call_groq_99" for m in msgs),
                "Groq tool_call_id korunmadi!",
            )
            return 200, {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "# Groq Native Raporu\n\n" + ("Çok hızlı ve detaylı rapor. " * 5),
                        }
                    }
                ]
            }

        with MockHTTPServer(groq_native_handler) as mock:
            cfg = AgentConfig(
                data_dir=self.tmp_path / "q_data",
                reports_dir=self.tmp_path / "q_reports",
                default_provider="groq",
                groq_api_key="gsk_TestKey1234567890",
                groq_base_url=mock.base_url,
                groq_model="llama-3.3-70b-versatile",
            )
            cfg.ensure_dirs()
            store = ResearchStorage(cfg.db_path, cfg.reports_dir)
            tools = StubToolRegistry(store)
            agent = WebResearchAgent(cfg, store, tool_registry=tools)
            res = agent.run_research("Groq testi", provider="groq")
        self.assertTrue(res["ok"])
        self.assertIn("Groq Native Raporu", res["answer"])

        # 2) tool_use_failed -> ReAct fallback
        def groq_fallback_handler(_method: str, _path: str, body: dict[str, Any] | None, step: int) -> tuple[int, dict[str, Any]]:
            if step == 1 and (body or {}).get("tools"):
                return 400, {"error": {"message": "tool_use_failed: Failed to call a function"}}
            return 200, {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "# Groq ReAct Raporu\n\n" + ("Yedek modda tamamlandı. " * 5),
                        }
                    }
                ]
            }

        events: list[dict[str, Any]] = []
        with MockHTTPServer(groq_fallback_handler) as mock:
            gp = GroqProvider("gsk_test", base_url=mock.base_url)
            cfg2 = AgentConfig(
                data_dir=self.tmp_path / "q2_data",
                reports_dir=self.tmp_path / "q2_reports",
                groq_api_key="gsk_test",
                groq_base_url=mock.base_url,
            )
            cfg2.ensure_dirs()
            store2 = ResearchStorage(cfg2.db_path, cfg2.reports_dir)
            agent2 = WebResearchAgent(cfg2, store2, tool_registry=StubToolRegistry(store2), provider_factory=lambda *_: gp)
            res2 = agent2.run_research("Groq fallback", provider="groq", on_event=events.append)
        self.assertTrue(res2["ok"])
        self.assertIn("fallback", [e["type"] for e in events])

    def test_storage_migration_adds_provider_column(self) -> None:
        import sqlite3

        legacy_db = self.tmp_path / "legacy" / "research_agent.db"
        legacy_reports = self.tmp_path / "legacy" / "reports"
        legacy_db.parent.mkdir(parents=True, exist_ok=True)
        legacy_reports.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(str(legacy_db))
        conn.execute(
            """
            CREATE TABLE reports (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                query TEXT NOT NULL,
                mode TEXT NOT NULL,
                model TEXT NOT NULL,
                content_md TEXT NOT NULL,
                sources_json TEXT NOT NULL,
                steps_json TEXT NOT NULL,
                file_path TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO reports VALUES (
                'old123', 'Eski Rapor', 'eski sorgu', 'genel', 'qwen2.5:3b',
                '# Eski', '[]', '[]', ?, '2026-01-01T00:00:00+00:00'
            )
            """,
            (str(legacy_reports / "old.md"),),
        )
        conn.commit()
        conn.close()

        migrated = ResearchStorage(legacy_db, legacy_reports)
        old_rec = migrated.get_report("old123")
        self.assertIsNotNone(old_rec)
        self.assertEqual(old_rec["provider"], "ollama")

        new_rec = migrated.save_report(
            title="Yeni Gemini Raporu",
            query="yeni",
            mode="urun",
            provider="gemini",
            model="gemini-2.5-flash",
            content_md="# Yeni",
        )
        self.assertEqual(migrated.get_report(new_rec["id"])["provider"], "gemini")

    def test_web_settings_and_provider_endpoints(self) -> None:
        def gemini_mock(method: str, path: str, _body: dict[str, Any] | None, _step: int) -> tuple[int, dict[str, Any]]:
            if method == "GET" and path.startswith("/v1beta/models"):
                return 200, {
                    "models": [
                        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                    ]
                }
            return 200, {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "# Web Gemini Raporu\n\n" + ("Gerçekçi test içeriği. " * 6)}]
                        }
                    }
                ]
            }

        port = _find_free_port()
        with MockHTTPServer(gemini_mock) as mock:
            cfg = AgentConfig(
                data_dir=self.tmp_path / "mp_data",
                reports_dir=self.tmp_path / "mp_reports",
                gemini_base_url=mock.base_url,
                ollama_base_url="http://127.0.0.1:9",
            )
            cfg.ensure_dirs()
            store = ResearchStorage(cfg.db_path, cfg.reports_dir)
            agent = WebResearchAgent(cfg, store, tool_registry=StubToolRegistry(store))
            app = create_app(config=cfg, storage=store, agent=agent)

            uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            server = uvicorn.Server(uv_config)
            t = threading.Thread(target=server.run, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                for _ in range(40):
                    try:
                        if requests.get(f"{base}/api/modes", timeout=1).status_code == 200:
                            break
                    except requests.RequestException:
                        time.sleep(0.1)

                # Baslangic health kontrolu
                h = requests.get(f"{base}/api/health", timeout=5).json()
                self.assertIn("ollama", h)
                self.assertIn("gemini", h)
                self.assertIn("groq", h)
                self.assertFalse(h["gemini"]["ok"])

                # Gemini anahtari kaydet ve maskeleme kontrolu yap
                secret = "AIzaSuperSecretKey9999"
                save_res = requests.post(
                    f"{base}/api/settings",
                    json={"default_provider": "gemini", "gemini_api_key": secret},
                    timeout=5,
                ).json()
                self.assertTrue(save_res["ok"])
                self.assertTrue(save_res["settings"]["gemini"]["configured"])
                self.assertNotIn(secret, json.dumps(save_res))
                self.assertTrue((cfg.data_dir / "settings.json").is_file())

                # Baglanti testi
                test_res = requests.post(
                    f"{base}/api/providers/test",
                    json={"provider": "gemini"},
                    timeout=5,
                ).json()
                self.assertTrue(test_res["ok"])
                self.assertIn("gemini-2.5-flash", test_res["models"])

                # Gemini ile SSE arastirma
                sse = requests.post(
                    f"{base}/api/research/stream",
                    json={"query": "Gemini SSE testi", "provider": "gemini", "mode": "genel"},
                    stream=True,
                    timeout=10,
                )
                events = [
                    json.loads(line[6:])
                    for line in sse.iter_lines(decode_unicode=True)
                    if line and line.startswith("data: ")
                ]
                done_ev = next(e for e in events if e["type"] == "done")
                self.assertEqual(done_ev["provider"], "gemini")
                self.assertIn("Web Gemini Raporu", done_ev["answer"])
            finally:
                server.should_exit = True
                t.join(timeout=3)

    def test_live_machine_fsm_transitions_and_telemetry(self) -> None:
        def handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "web_search", "arguments": {"query": "fsm testi"}}}
                        ],
                    }
                }
            if step == 2:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "fetch_webpage", "arguments": {"url": "https://example.org/ai-report"}}}
                        ],
                    }
                }
            if step == 3:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "save_report",
                                    "arguments": {
                                        "title": "FSM Telemetri Raporu",
                                        "content_markdown": "# FSM Telemetri Raporu\n\n" + ("Canlı durum makinesi verisi. " * 5),
                                    },
                                }
                            }
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# FSM Telemetri Raporu\n\n" + ("Canlı durum makinesi verisi. " * 5),
                }
            }

        events: list[dict[str, Any]] = []
        with MockOllamaServer(handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            result = agent.run_research("FSM test sorgusu", on_event=events.append)

        self.assertTrue(result["ok"])
        state_events = [e["to_state"] for e in events if e["type"] == "state_change"]
        self.assertEqual(state_events[0], "PLANNING")
        self.assertIn("SEARCHING", state_events)
        self.assertIn("READING", state_events)
        self.assertIn("SAVING", state_events)
        self.assertEqual(state_events[-1], "COMPLETED")

        llm_events = [e for e in events if e["type"] == "llm_step"]
        self.assertGreaterEqual(len(llm_events), 3)
        self.assertIn("duration_ms", llm_events[0])

        tool_results = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual(len(tool_results), 3)
        self.assertIn("duration_ms", tool_results[0])
        self.assertIn("raw_output", tool_results[0])
        self.assertIn("ts", tool_results[0])
        self.assertIn("elapsed_ms", tool_results[0])

        # SQLite icinde nihai COMPLETED telemetrisi guncellenmis olmali
        report_id = result["report"]["id"]
        loaded = self.storage.get_report(report_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["telemetry"]["final_state"], "COMPLETED")
        self.assertEqual(loaded["telemetry"]["tool_calls"], 3)
        self.assertGreaterEqual(len(loaded["telemetry"]["transitions"]), 6)

    def test_api_machine_endpoint_and_sse_fsm_events(self) -> None:
        def handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "web_search", "arguments": {"query": "live machine sse"}}}
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# Live Machine SSE Raporu\n\n" + ("Canlı akış doğrulandı. " * 6),
                }
            }

        port = _find_free_port()
        with MockOllamaServer(handler) as mock:
            cfg = AgentConfig(
                ollama_base_url=mock.base_url,
                data_dir=self.tmp_path / "lm_data",
                reports_dir=self.tmp_path / "lm_reports",
                default_model="qwen2.5:7b",
            )
            cfg.ensure_dirs()
            store = ResearchStorage(cfg.db_path, cfg.reports_dir)
            tools = StubToolRegistry(store)
            agent = WebResearchAgent(cfg, store, OllamaClient(mock.base_url, timeout=10), tools)
            app = create_app(config=cfg, storage=store, agent=agent)

            uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            server = uvicorn.Server(uv_config)
            t = threading.Thread(target=server.run, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                for _ in range(40):
                    try:
                        if requests.get(f"{base}/api/machine", timeout=1).status_code == 200:
                            break
                    except requests.RequestException:
                        time.sleep(0.1)

                m_before = requests.get(f"{base}/api/machine", timeout=5).json()
                self.assertIn("uptime_seconds", m_before)
                self.assertIn("python_version", m_before)
                self.assertIn("cpu_count", m_before)
                self.assertIn("active_runs", m_before)
                self.assertIn("saved_reports", m_before)
                self.assertEqual(m_before["last_state"]["state"], "IDLE")

                sse = requests.post(
                    f"{base}/api/research/stream",
                    json={"query": "Live machine test", "mode": "genel", "model": "qwen2.5:7b"},
                    stream=True,
                    timeout=10,
                )
                events = [
                    json.loads(line[6:])
                    for line in sse.iter_lines(decode_unicode=True)
                    if line and line.startswith("data: ")
                ]
                types = [e["type"] for e in events]
                self.assertIn("state_change", types)
                self.assertIn("llm_step", types)
                self.assertIn("tool_result", types)
                self.assertIn("done", types)

                m_after = requests.get(f"{base}/api/machine", timeout=5).json()
                self.assertEqual(m_after["completed_runs"], 1)
                self.assertEqual(m_after["saved_reports"], 1)
                self.assertEqual(m_after["last_state"]["state"], "COMPLETED")
            finally:
                server.should_exit = True
                t.join(timeout=3)

    def test_failure_recovery_and_guardrail_telemetry(self) -> None:
        # 1. adimda SSRF engeline takilacak yerel URL dene -> 2. adimda web_search ile kurtar -> 3. adimda tamamla
        def handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "fetch_webpage",
                                    "arguments": {"url": "http://127.0.0.1/secret"},
                                }
                            }
                        ],
                    }
                }
            if step == 2:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "web_search",
                                    "arguments": {"query": "guvenli alternatif kaynak"},
                                }
                            }
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# Guardrail Kurtarma Raporu\n\n" + ("Yerel adres engellendi ve kurtarıldı. " * 5),
                }
            }

        class GuardrailTestTools(StubToolRegistry):
            # fetch_webpage gercek validate_public_url SSRF korumasini calistirsin
            def fetch_webpage(self, url: str, max_chars: int = 5500) -> dict[str, Any]:
                return ToolRegistry.fetch_webpage(self, url, max_chars=max_chars)

        events: list[dict[str, Any]] = []
        with MockOllamaServer(handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = GuardrailTestTools(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            result = agent.run_research("SSRF guardrail testi", on_event=events.append)

        self.assertTrue(result["ok"])
        tel = result["telemetry"]
        self.assertGreaterEqual(tel["guardrails_blocked"], 1)
        self.assertGreaterEqual(tel["failed_calls"], 1)
        self.assertGreaterEqual(tel["recovered_calls"], 1)
        self.assertEqual(tel["failures"][0]["status"], "RECOVERED")
        self.assertTrue(tel["failures"][0]["guardrail_blocked"])
        self.assertTrue(bool(tel["failures"][0]["reaction"]))
        ev_types = [e["type"] for e in events]
        self.assertIn("failure_recorded", ev_types)
        self.assertIn("failure_recovered", ev_types)

    def test_mission_control_page_and_global_sse_broadcast(self) -> None:
        def handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "web_search", "arguments": {"query": "broadcast test"}}}
                        ],
                    }
                }
            return 200, {
                "message": {
                    "role": "assistant",
                    "content": "# Broadcast Raporu\n\n" + ("Canlı Mission Control yayını başarılı. " * 5),
                }
            }

        port = _find_free_port()
        with MockOllamaServer(handler) as mock:
            cfg = AgentConfig(
                ollama_base_url=mock.base_url,
                data_dir=self.tmp_path / "mc_data",
                reports_dir=self.tmp_path / "mc_reports",
                default_model="qwen2.5:7b",
            )
            cfg.ensure_dirs()
            store = ResearchStorage(cfg.db_path, cfg.reports_dir)
            tools = StubToolRegistry(store)
            agent = WebResearchAgent(cfg, store, OllamaClient(mock.base_url, timeout=10), tools)
            app = create_app(config=cfg, storage=store, agent=agent)

            uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            server = uvicorn.Server(uv_config)
            t = threading.Thread(target=server.run, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                for _ in range(40):
                    try:
                        if requests.get(f"{base}/api/machine/latest", timeout=1).status_code == 200:
                            break
                    except requests.RequestException:
                        time.sleep(0.1)

                mc_page = requests.get(f"{base}/mission-control", timeout=5)
                self.assertEqual(mc_page.status_code, 200)
                self.assertIn("MISSION CONTROL", mc_page.text)

                agent_page = requests.get(f"{base}/", timeout=5)
                self.assertEqual(agent_page.status_code, 200)
                self.assertIn("/mission-control", agent_page.text)

                # Mission Control SSE dinleyicisini ayri thread'de ac
                mc_events: list[dict[str, Any]] = []
                listener_ready = threading.Event()
                listener_done = threading.Event()

                def listen_mc() -> None:
                    with requests.get(f"{base}/api/machine/stream", stream=True, timeout=10) as resp:
                        for raw_line in resp.iter_lines(decode_unicode=True):
                            if not raw_line or not raw_line.startswith("data: "):
                                continue
                            ev = json.loads(raw_line[6:])
                            mc_events.append(ev)
                            if ev.get("type") == "snapshot":
                                listener_ready.set()
                            if ev.get("type") == "done":
                                break
                    listener_done.set()

                lt = threading.Thread(target=listen_mc, daemon=True)
                lt.start()
                self.assertTrue(listener_ready.wait(timeout=4), "Mission Control SSE baglanamadi!")

                # Agent sekmesinden arastirma baslat
                run_resp = requests.post(
                    f"{base}/api/research/stream",
                    json={"query": "Broadcast testi", "mode": "genel", "model": "qwen2.5:7b"},
                    stream=True,
                    timeout=10,
                )
                for _ in run_resp.iter_lines(decode_unicode=True):
                    pass

                self.assertTrue(listener_done.wait(timeout=6), "Mission Control done olayini alamadi!")
                ev_types = [e["type"] for e in mc_events]
                self.assertIn("snapshot", ev_types)
                self.assertIn("run_started", ev_types)
                self.assertIn("state_change", ev_types)
                self.assertIn("tool_result", ev_types)
                self.assertIn("done", ev_types)
            finally:
                server.should_exit = True
                t.join(timeout=3)

    def test_auto_mode_detection_and_story_mode(self) -> None:
        # 5 modun tamaminin otomatik algilanmasini dogrula
        self.assertEqual(detect_research_mode("Bana uzayda geçen gizemli bir hikaye yaz")[0], "hikaye")
        self.assertEqual(detect_research_mode("Samsung Galaxy S26 ve S25 karşılaştır")[0], "urun")
        self.assertEqual(detect_research_mode("Yapay zeka not alma uygulamalarının rakip ve pazar analizi")[0], "rakip")
        self.assertEqual(detect_research_mode("Bugünkü teknoloji haberleri ve gündem özeti")[0], "haber")
        self.assertEqual(detect_research_mode("Kara delikler nasıl oluşur ayrıntılı anlat")[0], "genel")

        long_story = "# Yıldızlararası Fener\n\n" + (
            "Yağmur camlara vururken Kaptan Elif eski telsizden gelen zayıf sinyali dinledi. " * 12
        )

        def story_handler(body: dict[str, Any], _step: int) -> tuple[int, dict[str, Any]]:
            # Hikaye modunda web araci verilmemeli ve yaraticilik >= 0.7 olmali
            self.assertIsNone(body.get("tools"))
            temp = (body.get("options") or {}).get("temperature", 0)
            self.assertGreaterEqual(temp, 0.7)
            return 200, {"message": {"role": "assistant", "content": long_story}}

        events: list[dict[str, Any]] = []
        with MockOllamaServer(story_handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            result = agent.run_research(
                "Bana uzayda geçen gizemli bir hikaye yaz",
                mode="auto",
                on_event=events.append,
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "hikaye")
        self.assertTrue(result["auto_mode"])
        self.assertNotIn("## Kaynaklar", result["answer"])
        self.assertEqual(len(tools.calls), 0)
        mode_ev = next(e for e in events if e["type"] == "mode_detected")
        self.assertEqual(mode_ev["mode"], "hikaye")
        self.assertTrue(mode_ev["auto"])

    def test_auto_deepening_pass_expands_shallow_answer(self) -> None:
        short_draft = "Kara delikler uzayda çok güçlü çekim alanı olan gök cisimleridir."
        expanded = "# Kara Delikler Nasıl Oluşur?\n\n" + (
            "## Yıldız Çöküşü ve Olay Ufku\n"
            "Büyük kütleli bir yıldız yakıtını tükettiğinde kendi kütle çekimi altında hızla çöker. " * 12
        )

        def deepen_handler(_body: dict[str, Any], step: int) -> tuple[int, dict[str, Any]]:
            if step == 1:
                return 200, {"message": {"role": "assistant", "content": short_draft}}
            return 200, {"message": {"role": "assistant", "content": expanded}}

        with MockOllamaServer(deepen_handler) as mock:
            client = OllamaClient(mock.base_url, timeout=10)
            tools = StubToolRegistry(self.storage)
            agent = WebResearchAgent(self.config, self.storage, client, tools)
            result = agent.run_research("Kara delikler nasıl oluşur?", mode="auto")

        self.assertTrue(result["ok"])
        self.assertEqual(result["telemetry"]["llm_calls"], 2)
        self.assertEqual(result["telemetry"]["llm_metrics"][-1]["mode"], "deepen")
        self.assertIn("Olay Ufku", result["answer"])
        self.assertGreater(len(result["answer"]), len(short_draft))

    def test_render_cloud_mode_and_healthz(self) -> None:
        env = os.environ.copy()
        env["RENDER"] = "true"
        env["DEFAULT_PROVIDER"] = ""
        env["GEMINI_API_KEY"] = "AIzaMockRenderKey123456"
        env["DATA_DIR"] = str(self.tmp_path / "render_data")
        env["REPORTS_DIR"] = str(self.tmp_path / "render_reports")
        port = _find_free_port()

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "web.server:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            ready = False
            for _ in range(40):
                try:
                    r = requests.get(f"{base}/healthz", timeout=1)
                    if r.status_code == 200:
                        self.assertEqual(r.json(), {"ok": True})
                        ready = True
                        break
                except requests.RequestException:
                    time.sleep(0.15)
            self.assertTrue(ready, "Render factory uvicorn server /healthz yanit vermedi!")

            self.assertEqual(requests.get(f"{base}/", timeout=5).status_code, 200)
            self.assertEqual(requests.get(f"{base}/mission-control", timeout=5).status_code, 200)
            health = requests.get(f"{base}/api/health", timeout=5).json()
            self.assertTrue(health["is_cloud"])
            self.assertEqual(health["default_provider"], "gemini")
            self.assertFalse(health["ollama"]["ok"])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()

    def test_gemini_404_auto_fallback_to_35_flash_lite(self) -> None:
        seen_paths: list[str] = []

        def fallback_handler(_method: str, path: str, _body: dict[str, Any] | None, _step: int) -> tuple[int, dict[str, Any]]:
            seen_paths.append(path)
            if "gemini-2.5-flash" in path:
                return 404, {
                    "error": {
                        "message": "This model models/gemini-2.5-flash is no longer available to new users. Please update to models/gemini-3.5-flash-lite"
                    }
                }
            return 200, {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "Başarılı gemini-3.5-flash-lite yedeği."}]
                        }
                    }
                ]
            }

        with MockHTTPServer(fallback_handler) as mock:
            gp = GeminiProvider("AIzaTestKey", base_url=mock.base_url, timeout=5)
            out = gp.chat(
                model="gemini-2.5-flash",
                messages=[{"role": "user", "content": "Selam"}],
            )

        self.assertEqual(out["content"], "Başarılı gemini-3.5-flash-lite yedeği.")
        self.assertTrue(any("gemini-2.5-flash" in p for p in seen_paths))
        self.assertTrue(any("gemini-3.5-flash-lite" in p for p in seen_paths))

    def test_pre_tool_use_and_stop_gate_hooks_exit_code_2(self) -> None:
        runner = HookRunner()

        # PreToolUse hard blocks (exit code 2)
        h_loopback = runner.run_pre_tool_use("fetch_webpage", {"url": "http://127.0.0.1/admin"}, 1, "genel")
        self.assertEqual(h_loopback.exit_code, 2)
        self.assertTrue(h_loopback.blocked)

        h_scheme = runner.run_pre_tool_use("fetch_webpage", {"url": "file:///etc/passwd"}, 1, "genel")
        self.assertEqual(h_scheme.exit_code, 2)
        self.assertTrue(h_scheme.blocked)

        h_creative = runner.run_pre_tool_use("web_search", {"query": "test"}, 1, "hikaye")
        self.assertEqual(h_creative.exit_code, 2)
        self.assertTrue(h_creative.blocked)

        h_empty_save = runner.run_pre_tool_use("save_report", {"content_markdown": "  "}, 1, "genel")
        self.assertEqual(h_empty_save.exit_code, 2)
        self.assertTrue(h_empty_save.blocked)

        # PreToolUse allow (exit code 0)
        h_ok = runner.run_pre_tool_use("web_search", {"query": "python fastapi"}, 1, "genel")
        self.assertEqual(h_ok.exit_code, 0)
        self.assertFalse(h_ok.blocked)

        # Stop quality gate (exit code 2 on shallow answer, 0 on rich answer)
        s_block = runner.run_stop_gate(
            mode="genel",
            answer="Kısa yetersiz yanıt.",
            is_followup=False,
            min_answer_chars=550,
            auto_deepen=True,
        )
        self.assertEqual(s_block.exit_code, 2)
        self.assertTrue(s_block.blocked)

        s_pass = runner.run_stop_gate(
            mode="genel",
            answer="A" * 700,
            is_followup=False,
            min_answer_chars=550,
            auto_deepen=True,
        )
        self.assertEqual(s_pass.exit_code, 0)
        self.assertFalse(s_pass.blocked)


if __name__ == "__main__":
    unittest.main()
