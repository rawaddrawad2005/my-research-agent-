"""Standalone PreToolUse enforcement hook.

Contract:
  - Input  (stdin JSON): {"tool": str, "args": dict, "step": int, "mode": str}
  - Allow  (exit 0)    : {"decision": "allow"} on stdout
  - Block  (exit 2)    : instructive denial reason on stderr
"""

from __future__ import annotations

import ipaddress
import json
import socket
import sys
from urllib.parse import urlparse

WEB_TOOLS = {"web_search", "fetch_webpage", "search_wikipedia"}


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _check_fetch_url(url: str) -> str | None:
    raw = (url or "").strip()
    if not raw:
        return "URL boş olamaz. Geçerli bir genel http/https adresi girin."
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return f"Desteklenmeyen URL şeması engellendi ({parsed.scheme or 'yok'}). Yalnızca http/https kullanılabilir."
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return "Geçersiz URL engellendi: alan adı bulunamadı."
    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith(".local"):
        return f"Yerel ağ adresine erişim güvenlik nedeniyle engellendi ({hostname})."

    try:
        ip_obj = ipaddress.ip_address(hostname)
        if _is_forbidden_ip(ip_obj):
            return f"Özel veya yerel IP adresine erişim güvenlik nedeniyle engellendi ({hostname})."
        return None
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        # DNS cozumlemesini fetch_webpage runtime'ina birak; burada yalnizca bilinen SSRF engellenir
        return None

    for info in infos:
        ip_str = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_forbidden_ip(ip_obj):
            return f"Hedef alan adı özel/yerel bir IP'ye çözülüyor ({ip_str}), güvenlik nedeniyle engellendi."
    return None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        sys.stderr.write(f"PreToolUse hook invalid JSON input: {exc}\n")
        return 2

    tool = str(payload.get("tool") or "").strip()
    args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
    mode = str(payload.get("mode") or "genel").strip().lower()

    # Rule 1: Creative mode blocks outbound web tool calls
    if mode == "hikaye" and tool in WEB_TOOLS:
        sys.stderr.write(
            f"PreToolUse blocked: '{tool}' is disabled in creative mode (hikaye). Write an original narrative directly.\n"
        )
        return 2

    # Rule 2: Hard SSRF & URL scheme guard for fetch_webpage
    if tool == "fetch_webpage":
        reason = _check_fetch_url(str(args.get("url") or ""))
        if reason:
            sys.stderr.write(f"{reason}\n")
            return 2

    # Rule 3: Prevent empty report writes
    if tool == "save_report":
        content = str(args.get("content_markdown") or "").strip()
        if not content:
            sys.stderr.write("save_report engellendi: 'content_markdown' boş olamaz.\n")
            return 2

    sys.stdout.write(json.dumps({"decision": "allow", "tool": tool}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
