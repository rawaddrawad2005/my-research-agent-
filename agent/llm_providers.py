"""Coklu LLM saglayici katmani: Ollama (yerel), Google Gemini API ve Groq API."""

from __future__ import annotations

import json
import uuid
from typing import Any

import requests

from .config import AgentConfig, PROVIDERS, mask_api_key
from .ollama_client import (
    OllamaClient,
    OllamaConnectionError,
    OllamaError,
    OllamaModelNotFoundError,
    ToolsNotSupportedError,
)


class LLMError(Exception):
    """Genel LLM saglayici hatasi."""


class LLMConnectionError(LLMError):
    """Saglayiciya baglanilamadiginda firlatilir."""


class LLMAuthError(LLMError):
    """API anahtari eksik veya gecersiz oldugunda firlatilir."""


class LLMModelNotFoundError(LLMError):
    """Istenen model saglayicida bulunamadiginda firlatilir."""


class LLMToolsNotSupportedError(LLMError):
    """Secili model yerel tool-calling desteklemediginde firlatilir."""


def _safe_json_loads(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


class OllamaProvider:
    """Yerel Ollama istemcisini ortak saglayici arayuzune uyarlar."""

    name = "ollama"

    def __init__(self, client: OllamaClient) -> None:
        self.client = client

    def check_health(self, verify_remote: bool = True) -> dict[str, Any]:  # noqa: ARG002
        info = self.client.check_health()
        return {
            **info,
            "provider": self.name,
            "configured": bool(info.get("ok")),
            "masked_key": "",
        }

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int = 8192,
        temperature: float = 0.3,
    ) -> dict[str, Any]:
        clean_messages = []
        for msg in messages:
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                ollama_tcs = []
                for tc in msg["tool_calls"]:
                    if "function" in tc:
                        ollama_tcs.append(tc)
                    else:
                        ollama_tcs.append(
                            {
                                "function": {
                                    "name": tc.get("name", ""),
                                    "arguments": tc.get("arguments") or {},
                                }
                            }
                        )
                clean_messages.append(
                    {
                        "role": "assistant",
                        "content": str(msg.get("content") or ""),
                        "tool_calls": ollama_tcs,
                    }
                )
            elif role == "tool":
                clean_messages.append({"role": "tool", "content": str(msg.get("content") or "")})
            else:
                clean_messages.append({"role": role, "content": str(msg.get("content") or "")})

        try:
            resp = self.client.chat(
                model=model,
                messages=clean_messages,
                tools=tools,
                num_ctx=num_ctx,
                temperature=temperature,
            )
        except ToolsNotSupportedError as exc:
            raise LLMToolsNotSupportedError(str(exc)) from exc
        except OllamaConnectionError as exc:
            raise LLMConnectionError(str(exc)) from exc
        except OllamaModelNotFoundError as exc:
            raise LLMModelNotFoundError(str(exc)) from exc
        except OllamaError as exc:
            raise LLMError(str(exc)) from exc

        assistant_msg = resp.get("message") or {}
        content = str(assistant_msg.get("content") or "").strip()
        normalized_calls = []
        for idx, tc in enumerate(assistant_msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            normalized_calls.append(
                {
                    "id": tc.get("id") or f"ollama_{idx}_{uuid.uuid4().hex[:6]}",
                    "name": str(fn.get("name") or "").strip(),
                    "arguments": _safe_json_loads(fn.get("arguments")),
                }
            )
        return {
            "content": content,
            "tool_calls": normalized_calls,
            "raw_message": None,
        }


def _convert_schema_for_gemini(schema: Any) -> Any:
    """JSON Schema nesnesini Gemini functionDeclarations uyumlu formata cevirir."""
    if isinstance(schema, list):
        return [_convert_schema_for_gemini(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    converted: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "type" and isinstance(v, str):
            converted[k] = v.upper()
        elif k == "properties" and isinstance(v, dict):
            converted[k] = {pk: _convert_schema_for_gemini(pv) for pk, pv in v.items()}
        elif k == "items":
            converted[k] = _convert_schema_for_gemini(v)
        elif k in ("description", "required", "enum"):
            converted[k] = v
    return converted


class GeminiProvider:
    """Google Gemini REST API saglayicisi (yerel function calling + Google Search grounding)."""

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com",
        timeout: int = 120,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _recommended(self) -> list[str]:
        return list(PROVIDERS["gemini"]["recommended_models"])

    def check_health(self, verify_remote: bool = False) -> dict[str, Any]:
        recommended = self._recommended()
        if not self.api_key:
            return {
                "ok": False,
                "provider": self.name,
                "configured": False,
                "masked_key": "",
                "models": recommended,
                "error": (
                    "Google Gemini API anahtarı henüz girilmemiş. "
                    "Ücretsiz anahtar almak için: https://aistudio.google.com/apikey"
                ),
            }

        if not verify_remote:
            return {
                "ok": True,
                "provider": self.name,
                "configured": True,
                "masked_key": mask_api_key(self.api_key),
                "models": recommended,
                "error": None,
            }

        url = f"{self.base_url}/v1beta/models"
        try:
            resp = requests.get(url, params={"key": self.api_key}, timeout=8)
            if resp.status_code in (400, 401, 403):
                err_msg = self._extract_error(resp)
                return {
                    "ok": False,
                    "provider": self.name,
                    "configured": True,
                    "masked_key": mask_api_key(self.api_key),
                    "models": recommended,
                    "error": f"Gemini API anahtarı doğrulanamadı: {err_msg}",
                }
            resp.raise_for_status()
            payload = resp.json()
            discovered: list[str] = []
            for m in payload.get("models") or []:
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                raw_name = str(m.get("name") or "")
                short_name = raw_name.replace("models/", "")
                lower_name = short_name.lower()
                if (
                    short_name.startswith("gemini-")
                    and "embedding" not in lower_name
                    and "imagen" not in lower_name
                    and "tts" not in lower_name
                    and "audio" not in lower_name
                    and "veo" not in lower_name
                ):
                    discovered.append(short_name)

            # Onerilen ve yeni gemini-3* modellerini basa al
            ordered = [m for m in recommended if m in discovered]
            for m in discovered:
                if m.startswith("gemini-3") and m not in ordered:
                    ordered.append(m)
            for m in discovered:
                if m not in ordered:
                    ordered.append(m)
            return {
                "ok": True,
                "provider": self.name,
                "configured": True,
                "masked_key": mask_api_key(self.api_key),
                "models": ordered[:15] if ordered else recommended,
                "error": None,
            }
        except requests.RequestException as exc:
            return {
                "ok": False,
                "provider": self.name,
                "configured": True,
                "masked_key": mask_api_key(self.api_key),
                "models": recommended,
                "error": f"Gemini bağlantı hatası: {exc}",
            }

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int = 8192,  # noqa: ARG002
        temperature: float = 0.3,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise LLMAuthError(
                "Google Gemini API anahtarı girilmemiş. Web arayüzündeki 'Sağlayıcı & API Ayarları' "
                "bölümünden ücretsiz anahtarınızı ekleyin."
            )

        system_text = ""
        contents: list[dict[str, Any]] = []
        pending_tool_parts: list[dict[str, Any]] = []

        def flush_tool_parts() -> None:
            if pending_tool_parts:
                contents.append({"role": "user", "parts": list(pending_tool_parts)})
                pending_tool_parts.clear()

        for msg in messages:
            role = msg.get("role")
            if role == "system":
                system_text = str(msg.get("content") or "")
                continue

            if role == "tool":
                tool_name = str(msg.get("tool_name") or "tool")
                parsed = _safe_json_loads(msg.get("content"))
                if not parsed:
                    parsed = {"text": str(msg.get("content") or "")}
                pending_tool_parts.append(
                    {
                        "functionResponse": {
                            "name": tool_name,
                            "response": {"result": parsed},
                        }
                    }
                )
                continue

            flush_tool_parts()

            if role == "assistant":
                raw_msg = msg.get("raw_message")
                if isinstance(raw_msg, dict) and isinstance(raw_msg.get("parts"), list):
                    contents.append({"role": "model", "parts": raw_msg["parts"]})
                    continue

                parts: list[dict[str, Any]] = []
                text = str(msg.get("content") or "").strip()
                if text:
                    parts.append({"text": text})
                for tc in msg.get("tool_calls") or []:
                    fn_name = tc.get("name") or (tc.get("function") or {}).get("name")
                    fn_args = tc.get("arguments") if "arguments" in tc else (tc.get("function") or {}).get("arguments", {})
                    if fn_name:
                        parts.append(
                            {
                                "functionCall": {
                                    "name": fn_name,
                                    "args": _safe_json_loads(fn_args),
                                }
                            }
                        )
                if parts:
                    contents.append({"role": "model", "parts": parts})
                continue

            # user role
            text = str(msg.get("content") or "")
            contents.append({"role": "user", "parts": [{"text": text}]})

        flush_tool_parts()

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
            },
        }
        if system_text:
            payload["systemInstruction"] = {"parts": [{"text": system_text}]}
        if tools:
            declarations = []
            for t in tools:
                fn = t.get("function") or {}
                declarations.append(
                    {
                        "name": fn.get("name", ""),
                        "description": fn.get("description", ""),
                        "parameters": _convert_schema_for_gemini(fn.get("parameters") or {"type": "object", "properties": {}}),
                    }
                )
            payload["tools"] = [{"functionDeclarations": declarations}]

        url = f"{self.base_url}/v1beta/models/{model}:generateContent"
        try:
            resp = requests.post(url, params={"key": self.api_key}, json=payload, timeout=self.timeout)
        except requests.exceptions.ConnectionError as exc:
            raise LLMConnectionError(f"Gemini API sunucusuna bağlanılamadı: {exc}") from exc
        except requests.exceptions.Timeout as exc:
            raise LLMError(f"Gemini yanıtı {self.timeout} saniye içinde tamamlanmadı.") from exc
        except requests.RequestException as exc:
            raise LLMError(f"Gemini isteği başarısız: {exc}") from exc

        if resp.status_code == 404 and model != "gemini-3.5-flash-lite":
            err_404 = self._extract_error(resp).lower()
            if "no longer available" in err_404 or "not found" in err_404:
                return self.chat(
                    model="gemini-3.5-flash-lite",
                    messages=messages,
                    tools=tools,
                    num_ctx=num_ctx,
                    temperature=temperature,
                )

        if resp.status_code >= 400:
            err = self._extract_error(resp)
            lower = err.lower()
            if resp.status_code in (401, 403) or "api key" in lower or "api_key" in lower:
                raise LLMAuthError(f"Gemini API anahtarı hatası: {err}")
            if resp.status_code == 404:
                raise LLMModelNotFoundError(f"Gemini modeli bulunamadı ('{model}'): {err}")
            if resp.status_code == 429:
                raise LLMError(f"Gemini hız/kota sınırına ulaşıldı (biraz bekleyip tekrar deneyin): {err}")
            if resp.status_code == 400 and "tool" in lower and ("not support" in lower or "unsupported" in lower):
                raise LLMToolsNotSupportedError(err)
            raise LLMError(f"Gemini HTTP {resp.status_code}: {err}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError(f"Gemini geçersiz JSON yanıtı döndürdü: {exc}") from exc

        candidates = data.get("candidates") or []
        if not candidates:
            feedback = data.get("promptFeedback") or {}
            raise LLMError(f"Gemini yanıt üretmedi: {feedback or 'boş yanıt'}")

        content_obj = candidates[0].get("content") or {}
        parts = content_obj.get("parts") or []
        text_chunks: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for idx, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            if part.get("thought"):
                continue
            if "text" in part and part["text"]:
                text_chunks.append(str(part["text"]))
            if "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                tool_calls.append(
                    {
                        "id": fc.get("id") or f"gemini_{idx}_{uuid.uuid4().hex[:6]}",
                        "name": str(fc.get("name") or "").strip(),
                        "arguments": _safe_json_loads(fc.get("args")),
                    }
                )

        return {
            "content": "\n".join(text_chunks).strip(),
            "tool_calls": tool_calls,
            "raw_message": {"parts": parts},
        }

    def grounded_web_search(
        self,
        query: str,
        model: str = "gemini-3.5-flash-lite",
        max_results: int = 5,
    ) -> dict[str, Any]:
        """Gemini Google Search grounding ile canli, CAPTCHA'siz web arama sonuclari getirir."""
        if not self.api_key:
            return {"error": "Gemini API anahtarı yapılandırılmamış."}

        url = f"{self.base_url}/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                f"Şu sorgu için güncel ve doğrulanmış web bilgilerini kısa maddeler "
                                f"halinde özetle (alakasız eş sesli sonuçları dahil etme): {query}"
                            )
                        }
                    ],
                }
            ],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.1},
        }
        try:
            resp = requests.post(url, params={"key": self.api_key}, json=payload, timeout=25)
            if resp.status_code >= 400:
                return {"error": f"Gemini arama hatası HTTP {resp.status_code}: {self._extract_error(resp)}"}
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            return {"error": f"Gemini Google Search hatası: {exc}"}

        candidates = data.get("candidates") or []
        if not candidates:
            return {"query": query, "engine": "gemini_google_search", "results": []}

        cand = candidates[0]
        summary_text = ""
        for part in (cand.get("content") or {}).get("parts") or []:
            if isinstance(part, dict) and part.get("text"):
                summary_text += str(part["text"]) + "\n"
        summary_text = summary_text.strip()

        metadata = cand.get("groundingMetadata") or {}
        chunks = metadata.get("groundingChunks") or []
        results: list[dict[str, str]] = []
        seen: set[str] = set()
        for chunk in chunks:
            web = chunk.get("web") if isinstance(chunk, dict) else None
            if not isinstance(web, dict):
                continue
            href = str(web.get("uri") or "").strip()
            title = str(web.get("title") or href).strip()
            if not href.startswith(("http://", "https://")) or href in seen:
                continue
            seen.add(href)
            results.append(
                {
                    "title": title[:140],
                    "url": href,
                    "snippet": summary_text[:320] if len(results) == 0 else "",
                }
            )
            if len(results) >= max_results:
                break

        return {
            "query": query,
            "engine": "gemini_google_search",
            "summary": summary_text[:1800],
            "results": results,
        }

    @staticmethod
    def _extract_error(resp: requests.Response) -> str:
        try:
            body = resp.json()
            err = body.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            return str(err or resp.text)
        except ValueError:
            return resp.text[:300]


class GroqProvider:
    """Groq OpenAI-uyumlu REST API saglayicisi."""

    name = "groq"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.groq.com/openai/v1",
        timeout: int = 120,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _recommended(self) -> list[str]:
        return list(PROVIDERS["groq"]["recommended_models"])

    def check_health(self, verify_remote: bool = False) -> dict[str, Any]:
        recommended = self._recommended()
        if not self.api_key:
            return {
                "ok": False,
                "provider": self.name,
                "configured": False,
                "masked_key": "",
                "models": recommended,
                "error": (
                    "Groq API anahtarı henüz girilmemiş. "
                    "Ücretsiz anahtar almak için: https://console.groq.com/keys"
                ),
            }

        if not verify_remote:
            return {
                "ok": True,
                "provider": self.name,
                "configured": True,
                "masked_key": mask_api_key(self.api_key),
                "models": recommended,
                "error": None,
            }

        url = f"{self.base_url}/models"
        try:
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=8,
            )
            if resp.status_code in (401, 403):
                return {
                    "ok": False,
                    "provider": self.name,
                    "configured": True,
                    "masked_key": mask_api_key(self.api_key),
                    "models": recommended,
                    "error": f"Groq API anahtarı doğrulanamadı: {self._extract_error(resp)}",
                }
            resp.raise_for_status()
            payload = resp.json()
            discovered = [
                str(m.get("id"))
                for m in payload.get("data") or []
                if isinstance(m, dict) and m.get("id") and "whisper" not in str(m.get("id")).lower()
            ]
            ordered = [m for m in recommended if m in discovered]
            for m in discovered:
                if m not in ordered:
                    ordered.append(m)
            return {
                "ok": True,
                "provider": self.name,
                "configured": True,
                "masked_key": mask_api_key(self.api_key),
                "models": ordered[:15] if ordered else recommended,
                "error": None,
            }
        except requests.RequestException as exc:
            return {
                "ok": False,
                "provider": self.name,
                "configured": True,
                "masked_key": mask_api_key(self.api_key),
                "models": recommended,
                "error": f"Groq bağlantı hatası: {exc}",
            }

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int = 8192,  # noqa: ARG002
        temperature: float = 0.3,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise LLMAuthError(
                "Groq API anahtarı girilmemiş. Web arayüzündeki 'Sağlayıcı & API Ayarları' "
                "bölümünden ücretsiz anahtarınızı ekleyin."
            )

        openai_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                tc_list = []
                for idx, tc in enumerate(msg["tool_calls"]):
                    if "function" in tc:
                        fn = tc["function"]
                        name = fn.get("name", "")
                        args = fn.get("arguments", {})
                        tc_id = tc.get("id") or f"call_{idx}"
                    else:
                        name = tc.get("name", "")
                        args = tc.get("arguments", {})
                        tc_id = tc.get("id") or f"call_{idx}"
                    tc_list.append(
                        {
                            "id": tc_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False),
                            },
                        }
                    )
                openai_messages.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": tc_list,
                    }
                )
            elif role == "tool":
                openai_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(msg.get("tool_call_id") or "call_0"),
                        "content": str(msg.get("content") or ""),
                    }
                )
            else:
                openai_messages.append({"role": role, "content": str(msg.get("content") or "")})

        payload: dict[str, Any] = {
            "model": model,
            "messages": openai_messages,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        url = f"{self.base_url}/chat/completions"
        try:
            resp = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout,
            )
        except requests.exceptions.ConnectionError as exc:
            raise LLMConnectionError(f"Groq API sunucusuna bağlanılamadı: {exc}") from exc
        except requests.exceptions.Timeout as exc:
            raise LLMError(f"Groq yanıtı {self.timeout} saniye içinde tamamlanmadı.") from exc
        except requests.RequestException as exc:
            raise LLMError(f"Groq isteği başarısız: {exc}") from exc

        if resp.status_code >= 400:
            err = self._extract_error(resp)
            lower = err.lower()
            if resp.status_code in (401, 403):
                raise LLMAuthError(f"Groq API anahtarı hatası: {err}")
            if resp.status_code == 404:
                raise LLMModelNotFoundError(f"Groq modeli bulunamadı ('{model}'): {err}")
            if resp.status_code == 429:
                raise LLMError(f"Groq hız/kota sınırına ulaşıldı (biraz bekleyip tekrar deneyin): {err}")
            if resp.status_code == 400 and (
                "tool_use_failed" in lower
                or "does not support tools" in lower
                or "failed to call a function" in lower
            ):
                raise LLMToolsNotSupportedError(err)
            raise LLMError(f"Groq HTTP {resp.status_code}: {err}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError(f"Groq geçersiz JSON yanıtı döndürdü: {exc}") from exc

        choices = data.get("choices") or []
        if not choices:
            raise LLMError("Groq boş yanıt döndürdü.")

        message = choices[0].get("message") or {}
        content = str(message.get("content") or "").strip()
        normalized_calls: list[dict[str, Any]] = []
        for idx, tc in enumerate(message.get("tool_calls") or []):
            fn = tc.get("function") or {}
            normalized_calls.append(
                {
                    "id": tc.get("id") or f"call_{idx}_{uuid.uuid4().hex[:6]}",
                    "name": str(fn.get("name") or "").strip(),
                    "arguments": _safe_json_loads(fn.get("arguments")),
                }
            )

        return {
            "content": content,
            "tool_calls": normalized_calls,
            "raw_message": None,
        }

    @staticmethod
    def _extract_error(resp: requests.Response) -> str:
        try:
            body = resp.json()
            err = body.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            return str(err or resp.text)
        except ValueError:
            return resp.text[:300]


def create_provider(
    provider_name: str,
    config: AgentConfig,
    ollama_client: OllamaClient | None = None,
):
    """Isme gore uygun LLM saglayici nesnesini dondurur."""
    name = (provider_name or config.default_provider or "ollama").strip().lower()
    if name == "gemini":
        return GeminiProvider(
            api_key=config.gemini_api_key,
            base_url=config.gemini_base_url,
            timeout=config.ollama_timeout,
        )
    if name == "groq":
        return GroqProvider(
            api_key=config.groq_api_key,
            base_url=config.groq_base_url,
            timeout=config.ollama_timeout,
        )
    client = ollama_client or OllamaClient(
        base_url=config.ollama_base_url,
        timeout=config.ollama_timeout,
    )
    return OllamaProvider(client)
