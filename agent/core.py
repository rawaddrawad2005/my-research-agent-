"""Otonom Web Arastirma Ajani cekirdek dongusu ve canli durum makinesi (FSM)."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from .config import (
    AgentConfig,
    PROVIDERS,
    RESEARCH_MODES,
    build_system_prompt,
    detect_research_mode,
)
from .hooks import HookRunner
from .llm_providers import (
    GeminiProvider,
    LLMError,
    LLMToolsNotSupportedError,
    create_provider,
)
from .ollama_client import OllamaClient, parse_react_tool_call
from .storage import ResearchStorage
from .tools import TOOL_NAMES, ToolRegistry

EventCallback = Callable[[dict[str, Any]], None]
ProviderFactory = Callable[[str, AgentConfig, OllamaClient | None], Any]

# Acik Sonlu Durum Makinesi (FSM) Durumlari
STATE_IDLE = "IDLE"
STATE_PLANNING = "PLANNING"
STATE_SEARCHING = "SEARCHING"
STATE_READING = "READING"
STATE_SYNTHESIZING = "SYNTHESIZING"
STATE_SAVING = "SAVING"
STATE_COMPLETED = "COMPLETED"
STATE_CANCELLED = "CANCELLED"
STATE_ERROR = "ERROR"

_REACT_TOOL_INSTRUCTIONS = """
ÖNEMLİ — ARAÇ ÇAĞIRMA FORMATI:
Seçili model yerel tool-calling desteklemediği için bir araç çağırmak istediğinde YALNIZCA şu JSON bloğunu döndür:
```json
{"tool": "arac_adi", "args": {"parametre": "deger"}}
```
Kullanılabilir araçlar:
- web_search: {"query": "...", "max_results": 5}
- search_wikipedia: {"query": "...", "lang": "tr", "max_results": 3}
- fetch_webpage: {"url": "https://...", "max_chars": 5500}
- save_report: {"title": "...", "content_markdown": "..."}
- list_past_reports: {"limit": 10}
- read_past_report: {"report_id": "..."}

Yeterli bilgi topladığında JSON bloğu yazmadan doğrudan nihai Markdown raporu döndür.
""".strip()


def _tool_to_state(tool_name: str) -> str:
    if tool_name in ("web_search", "search_wikipedia"):
        return STATE_SEARCHING
    if tool_name == "save_report":
        return STATE_SAVING
    return STATE_READING


def _now_ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _truncate_raw_output(value: Any, max_chars: int = 2800) -> Any:
    """Ham arac ciktisini JSON yapisini bozmadan makul boyutta kirpar."""
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        return value[:max_chars].rstrip() + f"\n... [{len(value) - max_chars} karakter kısaltıldı]"
    if isinstance(value, dict):
        return {str(k): _truncate_raw_output(v, max_chars=max_chars) for k, v in value.items()}
    if isinstance(value, list):
        trimmed = [_truncate_raw_output(item, max_chars=max_chars) for item in value[:12]]
        if len(value) > 12:
            trimmed.append(f"... [{len(value) - 12} ek öğe]")
        return trimmed
    return value


def _extract_title_from_md(content_md: str, fallback: str) -> str:
    for line in (content_md or "").splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()[:140]
    return (fallback or "Araştırma Raporu").strip()[:140]


def _normalize_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def _summarize_tool_result(tool_name: str, result: dict[str, Any]) -> str:
    if result.get("error"):
        return f"Hata: {result['error']}"
    if tool_name == "web_search":
        count = len(result.get("results") or [])
        engine = result.get("engine", "web")
        return f"{count} sonuç bulundu ({engine})."
    if tool_name == "search_wikipedia":
        count = len(result.get("results") or [])
        return f"{count} Wikipedia sonucu bulundu ({result.get('lang', 'tr')})."
    if tool_name == "fetch_webpage":
        title = result.get("title") or result.get("url", "")
        length = len(result.get("content") or "")
        return f"Sayfa okundu: {title[:70]} ({length} karakter)"
    if tool_name == "save_report":
        return f"Rapor kaydedildi: {result.get('filename', result.get('report_id', 'ok'))}"
    if tool_name == "list_past_reports":
        return f"{result.get('count', 0)} geçmiş rapor listelendi."
    if tool_name == "read_past_report":
        return f"Geçmiş rapor okundu: {result.get('title', result.get('id', ''))}"
    return "Araç tamamlandı."


def _extract_sources(tool_name: str, result: dict[str, Any]) -> list[dict[str, str]]:
    if result.get("error"):
        return []
    found: list[dict[str, str]] = []
    if tool_name in ("web_search", "search_wikipedia"):
        for item in result.get("results") or []:
            url = str(item.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                found.append({"title": str(item.get("title") or url)[:140], "url": url})
    elif tool_name == "fetch_webpage":
        url = str(result.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            found.append({"title": str(result.get("title") or url)[:140], "url": url})
    return found


def _append_sources_if_missing(content_md: str, sources: list[dict[str, str]]) -> str:
    if not sources or not content_md:
        return content_md
    has_any_url = any(s["url"] in content_md for s in sources)
    has_sources_heading = bool(re.search(r"(?im)^##\s+kaynaklar\b", content_md))
    if has_sources_heading and has_any_url:
        return content_md
    lines = ["", "", "## Kaynaklar"]
    for src in sources:
        title = src["title"].replace("[", "(").replace("]", ")")
        lines.append(f"- [{title}]({src['url']})")
    return content_md.rstrip() + "\n" + "\n".join(lines) + "\n"


class WebResearchAgent:
    """Coklu LLM saglayicili, FSM telemetrili ve izlenebilir web arastirma ajani."""

    def __init__(
        self,
        config: AgentConfig,
        storage: ResearchStorage,
        ollama_client: OllamaClient | None = None,
        tool_registry: ToolRegistry | None = None,
        provider_factory: ProviderFactory | None = None,
        hook_runner: HookRunner | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.ollama = ollama_client or OllamaClient(
            base_url=config.ollama_base_url,
            timeout=config.ollama_timeout,
        )
        self._custom_tools = tool_registry is not None
        self.tools = tool_registry or ToolRegistry(
            storage=storage,
            web_timeout=config.web_timeout,
            gemini_search_fn=self._build_gemini_search_fn(),
        )
        self.provider_factory = provider_factory or create_provider
        self.hooks = hook_runner or HookRunner()

    def _build_gemini_search_fn(self) -> Callable[[str, int], dict[str, Any]]:
        def _search(query: str, max_results: int) -> dict[str, Any]:
            if not self.config.gemini_api_key:
                return {"error": "Gemini API anahtarı yok."}
            gp = GeminiProvider(
                api_key=self.config.gemini_api_key,
                base_url=self.config.gemini_base_url,
                timeout=30,
            )
            return gp.grounded_web_search(
                query=query,
                model=self.config.gemini_model or "gemini-3.5-flash-lite",
                max_results=max_results,
            )

        return _search

    def run_research(
        self,
        query: str,
        mode: str = "auto",
        model: str | None = None,
        max_steps: int | None = None,
        session_id: str | None = None,
        history: list[dict[str, Any]] | None = None,
        on_event: EventCallback | None = None,
        cancel_event: threading.Event | None = None,
        provider: str | None = None,
        channel: str = "web",
    ) -> dict[str, Any]:
        run_start = time.perf_counter()

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - run_start) * 1000)

        def _emit(event: dict[str, Any]) -> None:
            if on_event is not None:
                enriched = {"ts": _now_ts(), "elapsed_ms": _elapsed_ms(), **event}
                on_event(enriched)

        clean_query = (query or "").strip()
        if not clean_query:
            msg = "Araştırma konusu boş olamaz."
            _emit({"type": "error", "message": msg})
            return {"ok": False, "error": msg}

        raw_provider = (provider or self.config.default_provider or "ollama").strip().lower()
        active_provider = raw_provider if raw_provider in PROVIDERS else "ollama"
        requested_mode = (mode or "auto").strip().lower()
        if requested_mode in ("", "auto"):
            active_mode, mode_reason = detect_research_mode(clean_query)
            auto_selected = True
        elif requested_mode in RESEARCH_MODES:
            active_mode = requested_mode
            mode_reason = f"Kullanıcı tarafından seçildi: {RESEARCH_MODES[active_mode]['name']}"
            auto_selected = False
        else:
            active_mode, mode_reason = detect_research_mode(clean_query)
            auto_selected = True

        active_model = (model or self.config.default_model_for(active_provider)).strip()
        step_limit = max(1, min(int(max_steps or self.config.max_steps), 20))
        active_session_id = session_id or uuid.uuid4().hex[:12]
        is_creative = active_mode == "hikaye"
        effective_temp = max(self.config.temperature, 0.75) if is_creative else self.config.temperature
        active_tools = None if is_creative else self.tools.schemas

        if not self._custom_tools and self.tools.gemini_search_fn is None:
            self.tools.gemini_search_fn = self._build_gemini_search_fn()

        prior_messages: list[dict[str, Any]] = []
        is_followup = False
        if history is not None:
            prior_messages = list(history)
            is_followup = len(prior_messages) > 0
        elif session_id:
            existing_session = self.storage.get_session(session_id)
            if existing_session:
                prior_messages = list(existing_session.get("messages") or [])
                is_followup = len(prior_messages) > 0

        today = datetime.now().strftime("%Y-%m-%d")
        system_prompt = build_system_prompt(active_mode, today)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in prior_messages:
            if msg.get("role") in ("user", "assistant") and msg.get("content"):
                messages.append({"role": msg["role"], "content": str(msg["content"])})
        messages.append({"role": "user", "content": clean_query})

        llm = self.provider_factory(active_provider, self.config, self.ollama)

        collected_sources: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        steps_trace: list[dict[str, Any]] = []
        saved_report: dict[str, Any] | None = None
        react_mode = False
        final_answer = ""

        # FSM Telemetri Durumu
        current_state = STATE_IDLE
        transitions: list[dict[str, Any]] = []
        llm_metrics: list[dict[str, Any]] = []
        state_counts: dict[str, int] = {}
        tool_counts: dict[str, int] = {}
        guardrails_blocked = 0
        hooks_executed = 0
        hook_blocks = 0
        failures: list[dict[str, Any]] = []

        def _is_guardrail_error(tool_name: str, error_text: str) -> bool:
            lower = (error_text or "").lower()
            markers = (
                "engellendi",
                "güvenlik nedeniyle",
                "desteklenmeyen url şeması",
                "özel veya yerel ip",
                "yerel ağ adreslerine",
                "yönlendirme güvenlik",
            )
            if any(m in lower for m in markers):
                return True
            if tool_name in ("fetch_webpage", "save_report") and "boş olamaz" in lower:
                return True
            return False

        def _record_failure(
            step: int,
            tool_name: str,
            error_text: str,
            guardrail: bool = False,
            reaction: str | None = None,
            recovered: bool = False,
        ) -> dict[str, Any]:
            nonlocal guardrails_blocked
            if guardrail:
                guardrails_blocked += 1
            entry: dict[str, Any] = {
                "index": len(failures) + 1,
                "step": step,
                "tool": tool_name,
                "error": str(error_text)[:420],
                "guardrail_blocked": guardrail,
                "reaction": reaction,
                "status": "RECOVERED" if recovered else "OPEN",
                "ts": _now_ts(),
                "elapsed_ms": _elapsed_ms(),
            }
            failures.append(entry)
            _emit({"type": "failure_recorded", "failure": dict(entry)})
            if recovered:
                _emit({"type": "failure_recovered", "failure": dict(entry)})
            return entry

        def _recover_open_failures(reaction_text: str) -> None:
            for item in failures:
                if item.get("status") == "OPEN":
                    item["status"] = "RECOVERED"
                    item["reaction"] = reaction_text
                    _emit({"type": "failure_recovered", "failure": dict(item)})

        def _transition(to_state: str, reason: str, step: int = 0) -> None:
            nonlocal current_state
            record = {
                "index": len(transitions) + 1,
                "from_state": current_state,
                "to_state": to_state,
                "reason": reason,
                "step": step,
                "ts": _now_ts(),
                "elapsed_ms": _elapsed_ms(),
            }
            transitions.append(record)
            current_state = to_state
            state_counts[to_state] = state_counts.get(to_state, 0) + 1
            _emit({"type": "state_change", **record})

        def _build_telemetry() -> dict[str, Any]:
            total_ms = _elapsed_ms()
            avg_llm_ms = int(sum(m["duration_ms"] for m in llm_metrics) / len(llm_metrics)) if llm_metrics else 0
            return {
                "channel": channel,
                "provider": active_provider,
                "model": active_model,
                "mode": active_mode,
                "auto_mode": auto_selected,
                "mode_reason": mode_reason,
                "query": clean_query,
                "final_state": current_state,
                "total_duration_ms": total_ms,
                "llm_calls": len(llm_metrics),
                "avg_llm_ms": avg_llm_ms,
                "tool_calls": len(steps_trace),
                "tool_success_count": sum(1 for s in steps_trace if s.get("ok")),
                "tool_counts": dict(tool_counts),
                "guardrails_blocked": guardrails_blocked,
                "hooks_executed": hooks_executed,
                "hook_blocks": hook_blocks,
                "failures": [dict(f) for f in failures],
                "failed_calls": len(failures),
                "recovered_calls": sum(1 for f in failures if f.get("status") == "RECOVERED"),
                "sources_count": len(collected_sources),
                "react_fallback_used": react_mode,
                "state_counts": dict(state_counts),
                "transitions": list(transitions),
                "llm_metrics": list(llm_metrics),
            }

        _emit(
            {
                "type": "start",
                "session_id": active_session_id,
                "channel": channel,
                "query": clean_query,
                "mode": active_mode,
                "provider": active_provider,
                "model": active_model,
                "max_steps": step_limit,
                "is_followup": is_followup,
            }
        )
        _emit(
            {
                "type": "mode_detected",
                "mode": active_mode,
                "mode_name": str(RESEARCH_MODES[active_mode]["name"]),
                "auto": auto_selected,
                "reason": mode_reason,
            }
        )

        def _handle_save(title: str, content_md: str) -> dict[str, Any]:
            nonlocal saved_report
            final_md = _append_sources_if_missing(content_md, collected_sources)
            saved_report = self.storage.save_report(
                title=title or _extract_title_from_md(final_md, clean_query),
                query=clean_query,
                mode=active_mode,
                provider=active_provider,
                model=active_model,
                content_md=final_md,
                sources=collected_sources,
                steps=steps_trace,
                telemetry=_build_telemetry(),
            )
            _emit({"type": "saved", "report": saved_report})
            return {
                "ok": True,
                "report_id": saved_report["id"],
                "filename": saved_report["filename"],
                "file_path": saved_report["file_path"],
            }

        def _add_sources(items: list[dict[str, str]]) -> list[dict[str, str]]:
            added = []
            for src in items:
                url = src["url"]
                if url not in seen_urls:
                    seen_urls.add(url)
                    collected_sources.append(src)
                    added.append(src)
            return added

        def _execute_and_record_tool(step: int, tool_name: str, tool_args: dict[str, Any]) -> dict[str, Any]:
            nonlocal hooks_executed, hook_blocks
            _recover_open_failures(f"Ajan tepkisi: {tool_name} aracını çağırdı")
            tool_counts[tool_name] = tool_counts.get(tool_name, 0) + 1
            _transition(_tool_to_state(tool_name), f"{tool_name} çalıştırılıyor", step=step)
            _emit({"type": "tool_call", "step": step, "tool": tool_name, "args": tool_args, "call_count": tool_counts[tool_name]})

            # Hard PreToolUse Hook (subprocess exit code 2 blocks execution)
            pre_hook = self.hooks.run_pre_tool_use(tool_name, tool_args, step=step, mode=active_mode)
            hooks_executed += 1
            if pre_hook.blocked:
                hook_blocks += 1
                result: dict[str, Any] = {
                    "error": pre_hook.reason,
                    "blocked_by": "pre_tool_use",
                    "exit_code": pre_hook.exit_code,
                }
                summary = f"Hata (PreToolUse exit {pre_hook.exit_code}): {pre_hook.reason}"
                raw_output = _truncate_raw_output(result)
                steps_trace.append(
                    {
                        "step": step,
                        "tool": tool_name,
                        "args": tool_args,
                        "ok": False,
                        "summary": summary,
                        "duration_ms": pre_hook.duration_ms,
                        "sources_added": [],
                        "raw_output": raw_output,
                    }
                )
                _emit(
                    {
                        "type": "tool_result",
                        "step": step,
                        "tool": tool_name,
                        "args": tool_args,
                        "ok": False,
                        "summary": summary,
                        "duration_ms": pre_hook.duration_ms,
                        "sources_added": [],
                        "raw_output": raw_output,
                    }
                )
                _record_failure(
                    step=step,
                    tool_name=tool_name,
                    error_text=pre_hook.reason,
                    guardrail=True,
                )
                return result

            t0 = time.perf_counter()
            result = self.tools.execute(tool_name, tool_args, save_callback=_handle_save)
            duration_ms = int((time.perf_counter() - t0) * 1000)
            ok = "error" not in result
            summary = _summarize_tool_result(tool_name, result)
            sources_added = _add_sources(_extract_sources(tool_name, result))
            raw_output = _truncate_raw_output(result)

            trace_entry = {
                "step": step,
                "tool": tool_name,
                "args": tool_args,
                "ok": ok,
                "summary": summary,
                "duration_ms": duration_ms,
                "sources_added": sources_added,
                "raw_output": raw_output,
            }
            steps_trace.append(trace_entry)
            _emit(
                {
                    "type": "tool_result",
                    "step": step,
                    "tool": tool_name,
                    "args": tool_args,
                    "ok": ok,
                    "summary": summary,
                    "duration_ms": duration_ms,
                    "sources_added": sources_added,
                    "raw_output": raw_output,
                }
            )
            if not ok:
                err_text = str(result.get("error") or summary)
                _record_failure(
                    step=step,
                    tool_name=tool_name,
                    error_text=err_text,
                    guardrail=_is_guardrail_error(tool_name, err_text),
                )
            return result

        try:
            for step in range(1, step_limit + 1):
                if cancel_event and cancel_event.is_set():
                    _transition(STATE_CANCELLED, "Kullanıcı durdurma isteği gönderdi", step=step)
                    _emit({"type": "cancelled", "message": "Araştırma kullanıcı tarafından durduruldu."})
                    return {
                        "ok": False,
                        "cancelled": True,
                        "session_id": active_session_id,
                        "steps": steps_trace,
                        "sources": collected_sources,
                        "telemetry": _build_telemetry(),
                    }

                _transition(
                    STATE_PLANNING,
                    f"Adım {step}/{step_limit}: Sıradaki eylem planlanıyor",
                    step=step,
                )
                _emit(
                    {
                        "type": "status",
                        "step": step,
                        "message": (
                            f"Adım {step}/{step_limit}: Model düşünüyor ve sıradaki eyleme karar veriyor..."
                            if not react_mode
                            else f"Adım {step}/{step_limit} (ReAct modu): Model düşünüyor..."
                        ),
                    }
                )

                llm_t0 = time.perf_counter()
                if not react_mode:
                    try:
                        response = llm.chat(
                            model=active_model,
                            messages=messages,
                            tools=active_tools,
                            num_ctx=self.config.num_ctx,
                            temperature=effective_temp,
                        )
                    except LLMToolsNotSupportedError:
                        react_mode = True
                        messages[0]["content"] = f"{system_prompt}\n\n{_REACT_TOOL_INSTRUCTIONS}"
                        _record_failure(
                            step=step,
                            tool_name="native_tool_calling",
                            error_text="Seçili model yerel tool-calling desteklemiyor.",
                            guardrail=False,
                            reaction="Otomatik olarak ReAct JSON moduna geçildi.",
                            recovered=True,
                        )
                        _emit(
                            {
                                "type": "fallback",
                                "message": (
                                    "Seçili model yerel tool-calling desteklemiyor; "
                                    "ReAct JSON moduna otomatik geçildi."
                                ),
                            }
                        )
                        llm_t0 = time.perf_counter()
                        response = llm.chat(
                            model=active_model,
                            messages=messages,
                            tools=None,
                            num_ctx=self.config.num_ctx,
                            temperature=effective_temp,
                        )
                else:
                    response = llm.chat(
                        model=active_model,
                        messages=messages,
                        tools=None,
                        num_ctx=self.config.num_ctx,
                        temperature=effective_temp,
                    )
                llm_ms = int((time.perf_counter() - llm_t0) * 1000)

                content = str(response.get("content") or "").strip()
                native_tool_calls = response.get("tool_calls") or []
                raw_message = response.get("raw_message")

                # Yerel tool-calling yolu
                if not react_mode and not is_creative and native_tool_calls:
                    llm_entry = {
                        "step": step,
                        "duration_ms": llm_ms,
                        "provider": active_provider,
                        "model": active_model,
                        "mode": "native",
                        "decision": "tool_call",
                        "tool_count": len(native_tool_calls),
                    }
                    llm_metrics.append(llm_entry)
                    _emit({"type": "llm_step", **llm_entry})

                    messages.append(
                        {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": native_tool_calls,
                            "raw_message": raw_message,
                        }
                    )
                    for tc in native_tool_calls:
                        if cancel_event and cancel_event.is_set():
                            _transition(STATE_CANCELLED, "Araç yürütülürken durduruldu", step=step)
                            _emit(
                                {"type": "cancelled", "message": "Araştırma kullanıcı tarafından durduruldu."}
                            )
                            return {
                                "ok": False,
                                "cancelled": True,
                                "session_id": active_session_id,
                                "steps": steps_trace,
                                "sources": collected_sources,
                                "telemetry": _build_telemetry(),
                            }

                        tc_id = str(tc.get("id") or f"call_{step}")
                        tool_name = str(tc.get("name") or "").strip()
                        tool_args = _normalize_tool_args(tc.get("arguments"))
                        result = _execute_and_record_tool(step, tool_name, tool_args)
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "tool_name": tool_name,
                                "content": json.dumps(result, ensure_ascii=False),
                            }
                        )
                    continue

                # ReAct JSON yedek yolu
                if react_mode and not is_creative:
                    parsed_call = parse_react_tool_call(content, allowed_tools=TOOL_NAMES)
                    if parsed_call is not None:
                        tool_name, tool_args = parsed_call
                        llm_entry = {
                            "step": step,
                            "duration_ms": llm_ms,
                            "provider": active_provider,
                            "model": active_model,
                            "mode": "react",
                            "decision": "tool_call",
                            "tool_count": 1,
                        }
                        llm_metrics.append(llm_entry)
                        _emit({"type": "llm_step", **llm_entry})

                        messages.append({"role": "assistant", "content": content})
                        result = _execute_and_record_tool(step, tool_name, tool_args)
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"ARAÇ SONUCU ({tool_name}):\n"
                                    f"{json.dumps(result, ensure_ascii=False)}\n\n"
                                    "Başka bir araç gerekiyorsa JSON bloğu ile çağır; "
                                    "yeterli bilgi topladıysan nihai Markdown raporunu yaz."
                                ),
                            }
                        )
                        continue

                # Arac cagrisi yok -> nihai yanit
                llm_entry = {
                    "step": step,
                    "duration_ms": llm_ms,
                    "provider": active_provider,
                    "model": active_model,
                    "mode": "react" if react_mode else "native",
                    "decision": "final_answer",
                    "tool_count": 0,
                }
                llm_metrics.append(llm_entry)
                _emit({"type": "llm_step", **llm_entry})
                _transition(STATE_SYNTHESIZING, "Nihai rapor oluşturuldu", step=step)
                final_answer = content
                break
            else:
                if cancel_event and cancel_event.is_set():
                    _transition(STATE_CANCELLED, "Sentez öncesi durduruldu", step=step_limit)
                    _emit({"type": "cancelled", "message": "Araştırma kullanıcı tarafından durduruldu."})
                    return {
                        "ok": False,
                        "cancelled": True,
                        "session_id": active_session_id,
                        "steps": steps_trace,
                        "sources": collected_sources,
                        "telemetry": _build_telemetry(),
                    }
                _transition(STATE_SYNTHESIZING, "Maksimum adım sınırı: nihai rapor sentezleniyor", step=step_limit)
                _record_failure(
                    step=step_limit,
                    tool_name="max_steps_guard",
                    error_text=f"Maksimum adım sınırına ({step_limit}) ulaşıldı; sonsuz döngü koruması devreye girdi.",
                    guardrail=True,
                    reaction="Mevcut verilerle nihai rapor sentezine geçildi.",
                    recovered=True,
                )
                _emit(
                    {
                        "type": "status",
                        "step": step_limit,
                        "message": "Maksimum adım sınırına ulaşıldı; toplanan verilerle nihai rapor sentezleniyor...",
                    }
                )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Maksimum araştırma adımına ulaşıldı. Artık yeni araç çağırma; "
                            "şu ana kadar topladığın tüm gerçek bulgular ve kaynak URL'leri ile "
                            "eksiksiz, yapılandırılmış bir Markdown raporu yaz."
                        ),
                    }
                )
                synth_t0 = time.perf_counter()
                synth = llm.chat(
                    model=active_model,
                    messages=messages,
                    tools=None,
                    num_ctx=self.config.num_ctx,
                    temperature=self.config.temperature,
                )
                synth_ms = int((time.perf_counter() - synth_t0) * 1000)
                llm_entry = {
                    "step": step_limit,
                    "duration_ms": synth_ms,
                    "provider": active_provider,
                    "model": active_model,
                    "mode": "synthesis",
                    "decision": "final_answer",
                    "tool_count": 0,
                }
                llm_metrics.append(llm_entry)
                _emit({"type": "llm_step", **llm_entry})
                final_answer = str(synth.get("content") or "").strip()

        except LLMError as exc:
            _transition(STATE_ERROR, str(exc)[:180])
            _emit({"type": "error", "message": str(exc)})
            return {
                "ok": False,
                "error": str(exc),
                "session_id": active_session_id,
                "provider": active_provider,
                "steps": steps_trace,
                "telemetry": _build_telemetry(),
            }
        except Exception as exc:  # noqa: BLE001
            _transition(STATE_ERROR, f"Beklenmeyen hata: {exc}"[:180])
            _emit({"type": "error", "message": f"Beklenmeyen ajan hatası: {exc}"})
            return {
                "ok": False,
                "error": str(exc),
                "session_id": active_session_id,
                "provider": active_provider,
                "steps": steps_trace,
                "telemetry": _build_telemetry(),
            }

        if not final_answer and saved_report:
            final_answer = saved_report["content_md"]
        elif not final_answer:
            final_answer = "Model boş bir yanıt döndürdü. Lütfen farklı bir model veya daha net bir soru deneyin."

        # Stop Quality-Gate Hook (subprocess exit code 2 triggers deepening pass)
        stop_should_deepen = False
        if (
            self.config.auto_deepen
            and not is_followup
            and saved_report is None
            and not (cancel_event and cancel_event.is_set())
            and len(final_answer.strip()) > 0
        ):
            stop_hook = self.hooks.run_stop_gate(
                mode=active_mode,
                answer=final_answer,
                is_followup=is_followup,
                min_answer_chars=self.config.min_answer_chars,
                auto_deepen=self.config.auto_deepen,
            )
            hooks_executed += 1
            stop_should_deepen = stop_hook.blocked
            if stop_hook.blocked:
                hook_blocks += 1

        # Otomatik Derinlestirme (Self-Refine): Stop hook exit code 2 dondurdugunde calisir
        if stop_should_deepen:
            _transition(STATE_SYNTHESIZING, "Yanıt kısa kaldı; otomatik derinleştirme çalıştırılıyor")
            _emit(
                {
                    "type": "status",
                    "step": len(llm_metrics),
                    "message": "Yanıt derinleştiriliyor ve daha ayrıntılı hale getiriliyor...",
                }
            )
            if is_creative:
                expand_prompt = (
                    "Az önceki hikaye taslağını çok daha zengin, sürükleyici ve edebi hale getir:\n"
                    "- Karakterlerin duygularını ve motivasyonlarını derinleştir.\n"
                    "- Atmosfer, mekan ve beş duyu betimlemeleri ekle.\n"
                    "- Doğal diyaloglar ve güçlü bir doruk noktası / final yaz.\n"
                    "- En az 6-10 dolu paragraf uzunluğunda, akıcı Türkçe ile tamamla. `# Başlık` ile başla."
                )
            else:
                expand_prompt = (
                    "Az önceki yanıt biraz kısa kaldı. Lütfen doğruluktan şaşmadan ve yeni URL uydurmadan "
                    "aynı konuyu ÇOK DAHA DERİN ve KAPSAMLI şekilde genişlet:\n"
                    "- Düzenli alt başlıklar kullan (`##`, `###`).\n"
                    "- Konunun nasıl ve neden çalıştığını ayrıntılı anlat, somut örnekler ve pratik çıkarımlar ekle.\n"
                    "- Karşılaştırma veya maddeli özet varsa anlaşılır bir Markdown tablosu oluştur.\n"
                    "- Eksiksiz ve tatmin edici bir sonuç bölümüyle bitir."
                )
            try:
                deep_messages = [
                    *messages,
                    {"role": "assistant", "content": final_answer},
                    {"role": "user", "content": expand_prompt},
                ]
                deep_t0 = time.perf_counter()
                deep_resp = llm.chat(
                    model=active_model,
                    messages=deep_messages,
                    tools=None,
                    num_ctx=self.config.num_ctx,
                    temperature=effective_temp,
                )
                deep_ms = int((time.perf_counter() - deep_t0) * 1000)
                deep_text = str(deep_resp.get("content") or "").strip()
                deep_entry = {
                    "step": len(llm_metrics) + 1,
                    "duration_ms": deep_ms,
                    "provider": active_provider,
                    "model": active_model,
                    "mode": "deepen",
                    "decision": "expand_answer",
                    "tool_count": 0,
                }
                llm_metrics.append(deep_entry)
                _emit({"type": "llm_step", **deep_entry})
                if len(deep_text) > len(final_answer.strip()):
                    final_answer = deep_text
            except LLMError:
                pass

        if collected_sources:
            final_answer = _append_sources_if_missing(final_answer, collected_sources)

        _recover_open_failures("Ajan mevcut doğrulanmış bulgularla raporu tamamladı.")
        _transition(STATE_SAVING, "Rapor ve oturum kaydediliyor")
        if saved_report is None and not is_followup and len(final_answer.strip()) >= 80:
            saved_report = self.storage.save_report(
                title=_extract_title_from_md(final_answer, clean_query),
                query=clean_query,
                mode=active_mode,
                provider=active_provider,
                model=active_model,
                content_md=final_answer,
                sources=collected_sources,
                steps=steps_trace,
                telemetry=_build_telemetry(),
            )
            _emit({"type": "saved", "report": saved_report})

        updated_history = [
            msg for msg in messages[1:] if msg.get("role") in ("user", "assistant") and msg.get("content")
        ]
        if not updated_history or updated_history[-1].get("role") != "assistant":
            updated_history.append({"role": "assistant", "content": final_answer})

        session_title = (
            saved_report["title"]
            if saved_report
            else _extract_title_from_md(final_answer, clean_query)
        )
        self.storage.save_session(
            session_id=active_session_id,
            title=session_title,
            mode=active_mode,
            provider=active_provider,
            model=active_model,
            messages=updated_history,
            report_id=saved_report["id"] if saved_report else None,
        )

        _transition(STATE_COMPLETED, "Araştırma başarıyla tamamlandı")
        telemetry = _build_telemetry()
        if saved_report is not None:
            saved_report["telemetry"] = telemetry
            saved_report["steps"] = steps_trace
            self.storage.update_report_telemetry(saved_report["id"], telemetry, steps=steps_trace)

        done_payload = {
            "type": "done",
            "session_id": active_session_id,
            "mode": active_mode,
            "auto_mode": auto_selected,
            "mode_reason": mode_reason,
            "provider": active_provider,
            "model": active_model,
            "report": saved_report,
            "answer": final_answer,
            "sources": collected_sources,
            "steps": steps_trace,
            "telemetry": telemetry,
        }
        _emit(done_payload)
        return {
            "ok": True,
            **done_payload,
        }
