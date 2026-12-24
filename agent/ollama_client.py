"""Yerel Ollama HTTP istemcisi ve ReAct JSON arac cagirma ayristiricisi."""

from __future__ import annotations

import json
import re
from typing import Any

import requests


class OllamaError(Exception):
    """Genel Ollama hatasi."""


class OllamaConnectionError(OllamaError):
    """Ollama sunucusuna baglanilamadiginda firlatilir."""


class OllamaModelNotFoundError(OllamaError):
    """Istenen model yerel Ollama kurulumunda bulunamadiginda firlatilir."""


class ToolsNotSupportedError(OllamaError):
    """Secili model yerel tool-calling desteklemediginde firlatilir."""


class OllamaClient:
    """Ollama /api/tags ve /api/chat uclariyla konusan hafif istemci."""

    def __init__(self, base_url: str = "http://127.0.0.1:11434", timeout: int = 120) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def check_health(self, timeout: float = 4.0) -> dict[str, Any]:
        url = f"{self.base_url}/api/tags"
        try:
            resp = requests.get(url, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
            raw_models = payload.get("models") or []
            details = []
            names = []
            for m in raw_models:
                name = m.get("name") or m.get("model")
                if name:
                    names.append(name)
                    details.append(
                        {
                            "name": name,
                            "size": m.get("size"),
                            "modified_at": m.get("modified_at"),
                        }
                    )
            return {
                "ok": True,
                "base_url": self.base_url,
                "models": names,
                "details": details,
                "error": None,
            }
        except requests.exceptions.ConnectionError:
            return {
                "ok": False,
                "base_url": self.base_url,
                "models": [],
                "details": [],
                "error": (
                    f"Ollama sunucusuna bağlanılamadı ({self.base_url}). "
                    "Ollama'nın kurulu ve çalışır olduğundan emin olun (`ollama serve`)."
                ),
            }
        except requests.exceptions.RequestException as exc:
            return {
                "ok": False,
                "base_url": self.base_url,
                "models": [],
                "details": [],
                "error": f"Ollama durum kontrolü başarısız: {exc}",
            }
        except ValueError as exc:
            return {
                "ok": False,
                "base_url": self.base_url,
                "models": [],
                "details": [],
                "error": f"Ollama geçersiz JSON yanıtı döndürdü: {exc}",
            }

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int = 8192,
        temperature: float = 0.3,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/api/chat"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {
                "num_ctx": num_ctx,
                "temperature": temperature,
            },
        }
        if tools:
            payload["tools"] = tools

        try:
            resp = requests.post(url, json=payload, timeout=self.timeout)
        except requests.exceptions.ConnectionError as exc:
            raise OllamaConnectionError(
                f"Ollama sunucusuna bağlanılamadı ({self.base_url}). "
                "Ollama'yı kurup başlatın: `ollama serve`"
            ) from exc
        except requests.exceptions.Timeout as exc:
            raise OllamaError(
                f"Ollama yanıtı {self.timeout} saniye içinde tamamlanmadı. "
                "Daha hafif bir model (ör. `qwen2.5:3b`) deneyebilirsiniz."
            ) from exc
        except requests.exceptions.RequestException as exc:
            raise OllamaError(f"Ollama isteği başarısız oldu: {exc}") from exc

        if resp.status_code >= 400:
            err_text = ""
            try:
                err_text = str(resp.json().get("error") or resp.text)
            except ValueError:
                err_text = resp.text
            lower = err_text.lower()

            if resp.status_code == 400 and (
                "does not support tools" in lower or "tool" in lower and "not support" in lower
            ):
                raise ToolsNotSupportedError(err_text)

            if resp.status_code == 404 or "not found" in lower and "model" in lower:
                raise OllamaModelNotFoundError(
                    f"'{model}' modeli Ollama'da bulunamadı. "
                    f"İndirmek için terminalde çalıştırın: `ollama pull {model}`"
                )

            raise OllamaError(f"Ollama HTTP {resp.status_code}: {err_text}")

        try:
            return resp.json()
        except ValueError as exc:
            raise OllamaError(f"Ollama geçersiz JSON yanıtı döndürdü: {exc}") from exc


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)


def parse_react_tool_call(text: str, allowed_tools: set[str] | None = None) -> tuple[str, dict[str, Any]] | None:
    """ReAct yedek modunda model ciktisindan {"tool": "...", "args": {...}} blogunu ayiklar."""
    if not text or "tool" not in text:
        return None

    candidates: list[str] = [m.group(1).strip() for m in _FENCED_JSON_RE.finditer(text)]
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)

    # Metin icine gomulu ilk gecerli JSON nesnesini dene
    if not candidates:
        start = text.find("{")
        while start != -1:
            depth = 0
            in_str = False
            escape = False
            for idx in range(start, len(text)):
                ch = text[idx]
                if escape:
                    escape = False
                    continue
                if ch == "\\":
                    escape = True
                    continue
                if ch == '"':
                    in_str = not in_str
                    continue
                if in_str:
                    continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidates.append(text[start : idx + 1])
                        break
            start = text.find("{", start + 1)

    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        tool_name = obj.get("tool") or obj.get("name")
        args = obj.get("args") if "args" in obj else obj.get("arguments", {})
        if not isinstance(tool_name, str) or not tool_name.strip():
            continue
        tool_name = tool_name.strip()
        if allowed_tools is not None and tool_name not in allowed_tools:
            continue
        if not isinstance(args, dict):
            args = {}
        return tool_name, args

    return None
