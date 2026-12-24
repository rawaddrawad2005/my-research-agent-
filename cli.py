"""Otonom Web Arastirma Ajani terminal arayuzu (Ollama, Gemini ve Groq destekli)."""

from __future__ import annotations

import argparse
import sys

from agent.config import AgentConfig, PROVIDERS, RESEARCH_MODES
from agent.core import WebResearchAgent
from agent.llm_providers import create_provider
from agent.storage import ResearchStorage


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _print_event(event: dict) -> None:
    etype = event.get("type")
    if etype == "start":
        print(
            f"\n[Başladı] Sağlayıcı: {event.get('provider')} | Model: {event.get('model')} "
            f"| Maks. Adım: {event.get('max_steps')} | Oturum: {event.get('session_id')}"
        )
    elif etype == "mode_detected":
        prefix = "Otomatik Mod" if event.get("auto") else "Mod"
        print(f"  [{prefix}] {event.get('mode_name')} ({event.get('mode')}) — {event.get('reason', '')}")
    elif etype == "status":
        print(f"  ... {event.get('message', '')}")
    elif etype == "fallback":
        print(f"  [!] {event.get('message', '')}")
    elif etype == "tool_call":
        args = event.get("args") or {}
        if "query" in args:
            detail = f'query="{args["query"]}"'
        elif "url" in args:
            detail = f'url="{args["url"]}"'
        elif "title" in args:
            detail = f'title="{args["title"]}"'
        else:
            detail = str(args)
        print(f"  [Adım {event.get('step')}] Araç: {event.get('tool')}({detail})")
    elif etype == "tool_result":
        mark = "OK" if event.get("ok") else "HATA"
        print(f"           -> [{mark}] {event.get('summary', '')}")
    elif etype == "saved":
        report = event.get("report") or {}
        print(f"  [Kaydedildi] {report.get('file_path', report.get('filename', ''))}")
    elif etype == "error":
        print(f"\n[HATA] {event.get('message', '')}", file=sys.stderr)
    elif etype == "cancelled":
        print(f"\n[Durduruldu] {event.get('message', '')}")


def _print_reports(storage: ResearchStorage, limit: int = 20) -> None:
    reports = storage.list_reports(limit=limit)
    if not reports:
        print("Henüz kaydedilmiş rapor yok.")
        return
    print(f"\nKaydedilen Raporlar ({len(reports)}):")
    print("-" * 72)
    for r in reports:
        print(f"  ID: {r['id']} | {r['title']}")
        print(
            f"      Sağlayıcı: {r.get('provider', 'ollama')} | Model: {r['model']} "
            f"| Mod: {r['mode']} | Tarih: {r['created_at']}"
        )
        print(f"      Dosya: {r['file_path']}")
    print("-" * 72)


def _print_help() -> None:
    print(
        "\nEtkileşimli Komutlar:\n"
        "  /saglayici <ollama|gemini|groq>  LLM sağlayıcısını değiştir\n"
        "  /mod <auto|genel|urun|rakip|haber|hikaye>  Araştırma modunu değiştir\n"
        "  /model <model_adi>               Kullanılan model adını değiştir\n"
        "  /raporlar                        Kaydedilmiş raporları listele\n"
        "  /yeni                            Yeni oturum başlat (geçmişi temizle)\n"
        "  /yardim                          Bu yardım metnini göster\n"
        "  /cikis                           Programdan çık\n"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="Ollama, Google Gemini ve Groq destekli otonom Web Araştırma Ajanı (Terminal Arayüzü).",
    )
    parser.add_argument(
        "query",
        nargs="?",
        help="Araştırılacak konu (boş bırakılırsa etkileşimli mod açılır).",
    )
    parser.add_argument(
        "--provider",
        choices=list(PROVIDERS.keys()),
        default=None,
        help="LLM sağlayıcısı (ollama, gemini, groq).",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", *RESEARCH_MODES.keys()],
        default="auto",
        help="Araştırma/yazım modu (varsayılan: auto — sorguya göre otomatik seçilir).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Kullanılacak model adı (ör. gemini-2.5-flash, llama-3.3-70b-versatile, qwen2.5:7b).",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Maksimum araç çağırma adımı sayısı.",
    )
    parser.add_argument(
        "--ollama-url",
        default=None,
        help="Ollama sunucu adresi (varsayılan: http://127.0.0.1:11434).",
    )
    parser.add_argument(
        "--list-reports",
        action="store_true",
        help="Kaydedilmiş raporları listeler ve çıkar.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    cfg = AgentConfig()
    if args.ollama_url:
        cfg.ollama_base_url = args.ollama_url.rstrip("/")
    cfg.ensure_dirs()
    cfg.apply_saved_settings()

    storage = ResearchStorage(cfg.db_path, cfg.reports_dir)
    agent = WebResearchAgent(cfg, storage)

    if args.list_reports:
        _print_reports(storage)
        return 0

    active_provider = args.provider or cfg.default_provider
    active_mode = args.mode
    active_model = args.model or cfg.default_model_for(active_provider)
    max_steps = args.max_steps or cfg.max_steps

    # Tekli sorgu modu
    if args.query:
        result = agent.run_research(
            query=args.query,
            mode=active_mode,
            provider=active_provider,
            model=active_model,
            max_steps=max_steps,
            on_event=_print_event,
        )
        if not result.get("ok"):
            return 1
        print("\n" + "=" * 72)
        print(result.get("answer", ""))
        print("=" * 72)
        report = result.get("report")
        if report:
            print(f"\nRapor dosyası: {report['file_path']}")
        return 0

    # Etkilesimli REPL modu
    print("=" * 72)
    print("  Otonom Web Araştırma Ajanı — Etkileşimli Terminal")
    print(f"  Sağlayıcı: {active_provider} | Model: {active_model} | Mod: {active_mode}")
    print("  Komutları görmek için /yardim, çıkmak için /cikis yazın.")
    print("=" * 72)

    health = create_provider(active_provider, cfg, agent.ollama).check_health()
    if not health.get("ok"):
        print(f"\n[Uyarı] {health.get('error')}")
    else:
        print(f"\n[OK] {active_provider} hazır. Modeller: {', '.join((health.get('models') or [])[:5])}")

    session_id: str | None = None
    while True:
        try:
            prompt_label = (
                f"\n[{active_provider}:{active_mode}{' • oturum:' + session_id[:6] if session_id else ''}] > "
            )
            user_input = input(prompt_label).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nÇıkılıyor...")
            break

        if not user_input:
            continue

        if user_input.startswith("/"):
            parts = user_input.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""

            if cmd in ("/cikis", "/exit", "/quit"):
                print("Görüşmek üzere!")
                break
            if cmd in ("/yardim", "/help"):
                _print_help()
                continue
            if cmd == "/raporlar":
                _print_reports(storage)
                continue
            if cmd == "/yeni":
                session_id = None
                print("Yeni araştırma oturumu hazırlandı.")
                continue
            if cmd == "/saglayici":
                p = arg.lower()
                if p in PROVIDERS:
                    active_provider = p
                    active_model = cfg.default_model_for(p)
                    print(f"Sağlayıcı değiştirildi: {PROVIDERS[p]['name']} | Model: {active_model}")
                else:
                    print(f"Geçerli sağlayıcılar: {', '.join(PROVIDERS.keys())}")
                continue
            if cmd == "/mod":
                if arg == "auto" or arg in RESEARCH_MODES:
                    active_mode = arg
                    label = "Otomatik" if arg == "auto" else RESEARCH_MODES[active_mode]["name"]
                    print(f"Mod değiştirildi: {label} ({active_mode})")
                else:
                    print(f"Geçerli modlar: auto, {', '.join(RESEARCH_MODES.keys())}")
                continue
            if cmd == "/model":
                if arg:
                    active_model = arg
                    print(f"Model değiştirildi: {active_model}")
                else:
                    print(f"Aktif model: {active_model}")
                continue
            print("Bilinmeyen komut. Yardım için /yardim yazın.")
            continue

        result = agent.run_research(
            query=user_input,
            mode=active_mode,
            provider=active_provider,
            model=active_model,
            max_steps=max_steps,
            session_id=session_id,
            on_event=_print_event,
        )
        if result.get("ok"):
            session_id = result.get("session_id")
            print("\n" + "=" * 72)
            print(result.get("answer", ""))
            print("=" * 72)
            report = result.get("report")
            if report:
                print(f"\nRapor kaydedildi: {report['file_path']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
