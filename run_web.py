"""Web Arastirma Ajani arayuzunu baslatan giris noktasi."""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from agent.config import AgentConfig
from web.server import create_app


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _open_browsers_when_ready(host: str, port: int, timeout_s: float = 25.0) -> None:
    """Sunucu gercekten portu dinlemeye baslayana kadar bekler, sonra iki sekmeyi acar."""
    target_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((target_host, port), timeout=0.5):
                webbrowser.open(f"http://{target_host}:{port}")
                webbrowser.open_new_tab(f"http://{target_host}:{port}/mission-control")
                return
        except OSError:
            time.sleep(0.25)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Otonom Web Araştırma Ajanı web sunucusu.")
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Sunucu hazır olduğunda Ajan Arayüzü ve Mission Control sekmelerini otomatik açar.",
    )
    args = parser.parse_args(argv)

    cfg = AgentConfig()
    cfg.ensure_dirs()
    cfg.apply_saved_settings()
    app = create_app(cfg)

    print("=" * 60)
    print("  Otonom Web Araştırma Ajanı (Ollama / Gemini / Groq)")
    print(f"  Web Arayüzü     : http://{cfg.host}:{cfg.port}")
    print(f"  Mission Control : http://{cfg.host}:{cfg.port}/mission-control")
    print(f"  Varsayılan      : {cfg.default_provider} ({cfg.default_model_for(cfg.default_provider)})")
    print(f"  Ollama URL      : {cfg.ollama_base_url}")
    print("  Durdurmak için  : Ctrl + C (bu pencereyi açık bırakın)")
    print("=" * 60)

    if args.open_browser:
        threading.Thread(
            target=_open_browsers_when_ready,
            args=(cfg.host, cfg.port),
            daemon=True,
        ).start()

    try:
        uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
    except OSError as exc:
        print(f"\n[HATA] Sunucu {cfg.host}:{cfg.port} üzerinde başlatılamadı: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"\n[HATA] Beklenmeyen sunucu hatası: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
