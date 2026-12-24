"""Guvenli, API anahtari gerektirmeyen web arastirma ve hafiza araclari."""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any, Callable
from urllib.parse import parse_qs, urljoin, urlparse

import lxml.etree
import lxml.html
import requests

from .storage import ResearchStorage

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
MAX_FETCH_BYTES = 1_500_000  # 1.5 MB
_LANG_RE = re.compile(r"^[a-z]{2,3}$")
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_NOISE_TAGS = ("script", "style", "noscript", "svg", "iframe", "nav", "footer", "aside", "form")


def unwrap_ddg_url(href: str) -> str:
    """DuckDuckGo yonlendirme baglantisini (uddg parametresi) gercek URL'ye cozer."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        target = qs.get("uddg", [None])[0]
        if target:
            return target
    return href


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(url: str) -> tuple[bool, str]:
    """SSRF korumasi: yalnizca genel http/https adreslerine izin verir."""
    raw = (url or "").strip()
    if not raw:
        return False, "Boş URL."
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return False, f"Desteklenmeyen URL şeması: {parsed.scheme or 'yok'}. Yalnızca http/https kullanılabilir."
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return False, "Geçersiz URL: alan adı bulunamadı."
    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith(".local"):
        return False, "Yerel ağ adreslerine erişim güvenlik nedeniyle engellendi."

    # Dogrudan IP girildiyse kontrol et
    try:
        ip_obj = ipaddress.ip_address(hostname)
        if _is_forbidden_ip(ip_obj):
            return False, f"Özel veya yerel IP adresine erişim engellendi ({hostname})."
        return True, ""
    except ValueError:
        pass

    try:
        addr_infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        return False, f"Alan adı çözümlenemedi ({hostname}): {exc}"

    if not addr_infos:
        return False, f"Alan adı için IP bulunamadı: {hostname}"

    for info in addr_infos:
        ip_str = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_forbidden_ip(ip_obj):
            return False, f"Hedef alan adı özel/yerel bir IP'ye çözülüyor ({ip_str}), erişim engellendi."

    return True, ""


def extract_readable_text(html_content: str | bytes, max_chars: int = 5500) -> dict[str, Any]:
    """HTML belgesinden gereksiz ogeleri temizleyip okunabilir metni ve basligi cikarir."""
    safe_max = max(500, min(int(max_chars), 12000))
    if isinstance(html_content, bytes):
        doc = lxml.html.fromstring(html_content)
    else:
        doc = lxml.html.fromstring(html_content.encode("utf-8", errors="ignore"))

    title_nodes = doc.xpath("//title")
    title = _clean_line(title_nodes[0].text_content()) if title_nodes else ""

    for tag in _NOISE_TAGS:
        for el in doc.xpath(f"//{tag}"):
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)

    container = None
    for candidate_xpath in ("//article", "//main", "//body"):
        nodes = doc.xpath(candidate_xpath)
        if not nodes:
            continue
        candidate_text = nodes[0].text_content()
        if candidate_xpath in ("//article", "//main") and len(candidate_text.strip()) < 300:
            continue
        container = nodes[0]
        break

    if container is None:
        container = doc

    raw_text = container.text_content()
    lines = []
    for line in raw_text.splitlines():
        cleaned = _WHITESPACE_RE.sub(" ", line).strip()
        if cleaned:
            lines.append(cleaned)
    normalized = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()

    truncated = len(normalized) > safe_max
    if truncated:
        normalized = normalized[:safe_max].rstrip() + "\n... [metin kısaltıldı]"

    return {
        "title": title,
        "content": normalized,
        "truncated": truncated,
    }


def _clean_line(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", (text or "").replace("\n", " ")).strip()


def _parse_ddg_html(html_text: str, max_results: int) -> list[dict[str, str]]:
    doc = lxml.html.fromstring(html_text)
    results: list[dict[str, str]] = []
    blocks = doc.xpath("//div[contains(@class, 'result') and not(contains(@class, 'result--ad'))]")
    for block in blocks:
        link_nodes = block.xpath(".//a[contains(@class, 'result__a')]")
        if not link_nodes:
            continue
        link = link_nodes[0]
        title = _clean_line(link.text_content())
        href = unwrap_ddg_url(link.get("href", ""))
        if not href.startswith(("http://", "https://")) or not title:
            continue
        snippet_nodes = block.xpath(".//*[contains(@class, 'result__snippet')]")
        snippet = _clean_line(snippet_nodes[0].text_content()) if snippet_nodes else ""
        results.append({"title": title, "url": href, "snippet": snippet})
        if len(results) >= max_results:
            break
    return results


def _parse_ddg_lite(html_text: str, max_results: int) -> list[dict[str, str]]:
    doc = lxml.html.fromstring(html_text)
    results: list[dict[str, str]] = []
    links = doc.xpath("//a[contains(@class, 'result-link')]")
    snippets = doc.xpath("//td[contains(@class, 'result-snippet')]")
    for idx, link in enumerate(links):
        title = _clean_line(link.text_content())
        href = unwrap_ddg_url(link.get("href", ""))
        if not href.startswith(("http://", "https://")) or not title:
            continue
        snippet = _clean_line(snippets[idx].text_content()) if idx < len(snippets) else ""
        results.append({"title": title, "url": href, "snippet": snippet})
        if len(results) >= max_results:
            break
    return results


def _is_bot_challenge(text: str) -> bool:
    lower = (text or "").lower()
    markers = (
        "anomaly-modal",
        "bots use duckduckgo",
        "please complete the following challenge",
        "cf-chl-bypass",
    )
    return any(marker in lower for marker in markers)


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "İnternette arama yapar ve başlık, URL ve kısa özetlerden oluşan sonuç listesi döndürür. "
                "Farklı bakış açıları için birden fazla hedefli sorgu yapabilirsiniz."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Arama sorgusu (Türkçe veya İngilizce)."},
                    "max_results": {
                        "type": "integer",
                        "description": "İstenen sonuç sayısı (1-8 arası, varsayılan 5).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_wikipedia",
            "description": "Wikipedia üzerinde ansiklopedik kavram/arka plan araması yapar ve özet bilgi getirir.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Aranacak kavram veya konu."},
                    "lang": {"type": "string", "description": "Dil kodu ('tr', 'en' vb., varsayılan 'tr')."},
                    "max_results": {"type": "integer", "description": "En fazla sonuç sayısı (1-5)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "Verilen bir web sayfasının (http/https) ana metin içeriğini okur ve döndürür.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Okunacak tam URL."},
                    "max_chars": {
                        "type": "integer",
                        "description": "Döndürülecek maksimum karakter sayısı (500-12000, varsayılan 5500).",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_report",
            "description": "Hazırlanan nihai araştırma raporunu Markdown dosyası ve veritabanı olarak kaydeder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Rapor başlığı."},
                    "content_markdown": {
                        "type": "string",
                        "description": "Kaynakları da içeren tam Markdown rapor metni.",
                    },
                },
                "required": ["title", "content_markdown"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_past_reports",
            "description": "Daha önce kaydedilmiş araştırma raporlarını listeler (ID, başlık, mod, tarih).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Listelenecek maksimum rapor sayısı (varsayılan 10)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_past_report",
            "description": "Kaydedilmiş eski bir araştırma raporunun içeriğini ID'si ile okur.",
            "parameters": {
                "type": "object",
                "properties": {
                    "report_id": {"type": "string", "description": "Okunacak raporun ID değeri."},
                },
                "required": ["report_id"],
            },
        },
    },
]

TOOL_NAMES: set[str] = {schema["function"]["name"] for schema in TOOL_SCHEMAS}


class ToolRegistry:
    """Ajanin cagirabilecegi araclari yonetir ve calistirir."""

    def __init__(
        self,
        storage: ResearchStorage,
        web_timeout: int = 12,
        gemini_search_fn: Callable[[str, int], dict[str, Any]] | None = None,
    ) -> None:
        self.storage = storage
        self.web_timeout = web_timeout
        self.gemini_search_fn = gemini_search_fn

    @property
    def schemas(self) -> list[dict[str, Any]]:
        return TOOL_SCHEMAS

    def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        save_callback: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        safe_args = args if isinstance(args, dict) else {}
        try:
            if tool_name == "web_search":
                return self.web_search(
                    query=str(safe_args.get("query", "")),
                    max_results=int(safe_args.get("max_results", 5) or 5),
                )
            if tool_name == "search_wikipedia":
                return self.search_wikipedia(
                    query=str(safe_args.get("query", "")),
                    lang=str(safe_args.get("lang", "tr") or "tr"),
                    max_results=int(safe_args.get("max_results", 3) or 3),
                )
            if tool_name == "fetch_webpage":
                return self.fetch_webpage(
                    url=str(safe_args.get("url", "")),
                    max_chars=int(safe_args.get("max_chars", 5500) or 5500),
                )
            if tool_name == "save_report":
                title = str(safe_args.get("title", "")).strip()
                content = str(safe_args.get("content_markdown", "")).strip()
                if not content:
                    return {"error": "save_report için 'content_markdown' boş olamaz."}
                if save_callback is not None:
                    return save_callback(title, content)
                saved = self.storage.save_report(
                    title=title or "Araştırma Raporu",
                    query=title or "",
                    mode="genel",
                    model="manual",
                    content_md=content,
                    sources=[],
                    steps=[],
                )
                return {
                    "ok": True,
                    "report_id": saved["id"],
                    "filename": saved["filename"],
                    "file_path": saved["file_path"],
                }
            if tool_name == "list_past_reports":
                return self.list_past_reports(limit=int(safe_args.get("limit", 10) or 10))
            if tool_name == "read_past_report":
                return self.read_past_report(report_id=str(safe_args.get("report_id", "")))
            return {"error": f"Bilinmeyen araç: {tool_name}"}
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{tool_name} çalıştırılırken hata oluştu: {exc}"}

    def web_search(self, query: str, max_results: int = 5) -> dict[str, Any]:
        clean_query = (query or "").strip()
        if not clean_query:
            return {"error": "Arama sorgusu boş olamaz."}
        limit = max(1, min(int(max_results), 8))
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8"}
        challenge_seen = False

        # 1) DuckDuckGo HTML
        try:
            resp = requests.post(
                "https://html.duckduckgo.com/html/",
                data={"q": clean_query, "kl": "tr-tr"},
                headers=headers,
                timeout=self.web_timeout,
            )
            if resp.status_code == 200 and not _is_bot_challenge(resp.text):
                items = _parse_ddg_html(resp.text, limit)
                if items:
                    return {"query": clean_query, "engine": "duckduckgo_html", "results": items}
            elif _is_bot_challenge(resp.text):
                challenge_seen = True
        except requests.RequestException:
            pass

        # 2) DuckDuckGo Lite yedegi
        try:
            resp = requests.post(
                "https://lite.duckduckgo.com/lite/",
                data={"q": clean_query},
                headers=headers,
                timeout=self.web_timeout,
            )
            if resp.status_code == 200 and not _is_bot_challenge(resp.text):
                items = _parse_ddg_lite(resp.text, limit)
                if items:
                    return {"query": clean_query, "engine": "duckduckgo_lite", "results": items}
            elif _is_bot_challenge(resp.text):
                challenge_seen = True
        except requests.RequestException:
            pass

        # 3) Gemini Google Search grounding (API anahtari tanimliysa, CAPTCHA'siz canli arama)
        if self.gemini_search_fn is not None:
            try:
                g_res = self.gemini_search_fn(clean_query, limit)
                if g_res and not g_res.get("error") and (g_res.get("results") or g_res.get("summary")):
                    return g_res
            except Exception:  # noqa: BLE001
                pass

        # 4) Google News RSS yedegi (API anahtarsiz, guncel urun/teknoloji/haber sorgularinda cok etkilidir)
        news_items = self._search_google_news_rss(clean_query, limit)
        if news_items:
            return {
                "query": clean_query,
                "engine": "google_news_rss_fallback",
                "note": (
                    "Genel arama motoru geçici olarak engelli olduğu için "
                    "Google Haberler RSS yedeğinden güncel sonuçlar döndürüldü."
                ),
                "results": news_items,
            }

        # 5) Wikipedia API yedegi (tr -> en)
        for lang in ("tr", "en"):
            wiki = self.search_wikipedia(clean_query, lang=lang, max_results=min(limit, 5))
            wiki_items = wiki.get("results") or []
            if wiki_items:
                return {
                    "query": clean_query,
                    "engine": f"wikipedia_{lang}_fallback",
                    "note": (
                        "Genel arama motoru geçici olarak engelli/erişilemez olduğu için "
                        "Wikipedia yedeğinden sonuç döndürüldü."
                    ),
                    "results": [
                        {
                            "title": item["title"],
                            "url": item["url"],
                            "snippet": item.get("extract") or item.get("snippet", ""),
                        }
                        for item in wiki_items
                    ],
                }

        if challenge_seen:
            return {
                "query": clean_query,
                "error": (
                    "Arama motoru geçici bir bot doğrulaması döndürdü; güvenlik kuralları gereği "
                    "aşılmaya çalışılmadı. Doğrudan `search_wikipedia` veya bilinen bir URL ile "
                    "`fetch_webpage` deneyebilirsiniz."
                ),
            }
        return {
            "query": clean_query,
            "engine": "none",
            "results": [],
            "error": "Web aramasından sonuç alınamadı. İnternet bağlantısını kontrol edin veya farklı kelimeler deneyin.",
        }

    def _search_google_news_rss(self, query: str, max_results: int) -> list[dict[str, str]]:
        try:
            resp = requests.get(
                "https://news.google.com/rss/search",
                params={"q": query, "hl": "tr", "gl": "TR", "ceid": "TR:tr"},
                headers={"User-Agent": USER_AGENT},
                timeout=self.web_timeout,
            )
            if resp.status_code != 200:
                return []
            root = lxml.etree.fromstring(resp.content)
            items: list[dict[str, str]] = []
            for node in root.xpath("//channel/item"):
                title = _clean_line(node.findtext("title") or "")
                link = (node.findtext("link") or "").strip()
                pub_date = _clean_line(node.findtext("pubDate") or "")
                source_el = node.find("source")
                source_name = _clean_line(source_el.text or "") if source_el is not None else ""
                if not title or not link.startswith(("http://", "https://")):
                    continue
                snippet_parts = [p for p in (source_name, pub_date) if p]
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "snippet": " • ".join(snippet_parts),
                    }
                )
                if len(items) >= max_results:
                    break
            return items
        except (requests.RequestException, lxml.etree.XMLSyntaxError):
            return []

    def search_wikipedia(self, query: str, lang: str = "tr", max_results: int = 3) -> dict[str, Any]:
        clean_query = (query or "").strip()
        if not clean_query:
            return {"error": "Wikipedia sorgusu boş olamaz."}
        safe_lang = (lang or "tr").strip().lower()
        if not _LANG_RE.match(safe_lang):
            safe_lang = "tr"
        limit = max(1, min(int(max_results), 5))

        api_url = f"https://{safe_lang}.wikipedia.org/w/api.php"
        headers = {"User-Agent": "AtmosResearchAgent/1.0 (local research tool)"}
        try:
            search_resp = requests.get(
                api_url,
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": clean_query,
                    "srlimit": limit,
                    "format": "json",
                    "utf8": 1,
                },
                headers=headers,
                timeout=self.web_timeout,
            )
            search_resp.raise_for_status()
            hits = search_resp.json().get("query", {}).get("search", [])
            if not hits:
                return {"query": clean_query, "lang": safe_lang, "results": []}

            titles = [hit["title"] for hit in hits if hit.get("title")]
            extract_map: dict[str, tuple[str, str]] = {}
            try:
                extract_resp = requests.get(
                    api_url,
                    params={
                        "action": "query",
                        "prop": "extracts|info",
                        "inprop": "url",
                        "exintro": 1,
                        "explaintext": 1,
                        "exchars": 700,
                        "titles": "|".join(titles),
                        "format": "json",
                        "utf8": 1,
                    },
                    headers=headers,
                    timeout=self.web_timeout,
                )
                extract_resp.raise_for_status()
                pages = extract_resp.json().get("query", {}).get("pages", {})
                for page in pages.values():
                    t = page.get("title", "")
                    extract_map[t] = (
                        _clean_line(page.get("extract", "")),
                        page.get("fullurl", ""),
                    )
            except requests.RequestException:
                pass

            results = []
            for hit in hits:
                title = hit.get("title", "")
                raw_snippet = re.sub(r"<[^>]+>", "", hit.get("snippet", ""))
                extract, fullurl = extract_map.get(title, ("", ""))
                if not fullurl:
                    fullurl = f"https://{safe_lang}.wikipedia.org/wiki/{title.replace(' ', '_')}"
                results.append(
                    {
                        "title": title,
                        "url": fullurl,
                        "snippet": _clean_line(raw_snippet),
                        "extract": extract,
                    }
                )
            return {"query": clean_query, "lang": safe_lang, "results": results}
        except requests.RequestException as exc:
            return {"query": clean_query, "lang": safe_lang, "error": f"Wikipedia erişim hatası: {exc}"}
        except ValueError as exc:
            return {"query": clean_query, "lang": safe_lang, "error": f"Wikipedia JSON hatası: {exc}"}

    def fetch_webpage(self, url: str, max_chars: int = 5500) -> dict[str, Any]:
        ok, reason = validate_public_url(url)
        if not ok:
            return {"url": url, "error": reason}

        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5"}
        current_url = url.strip()
        try:
            # Yonlendirmeleri SSRF kontrolu ile elle izle
            resp = None
            for _ in range(4):
                resp = requests.get(
                    current_url,
                    headers=headers,
                    timeout=self.web_timeout,
                    stream=True,
                    allow_redirects=False,
                )
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")
                    resp.close()
                    if not location:
                        break
                    next_url = urljoin(current_url, location)
                    ok, reason = validate_public_url(next_url)
                    if not ok:
                        return {"url": next_url, "error": f"Yönlendirme güvenlik nedeniyle engellendi: {reason}"}
                    current_url = next_url
                    continue
                break

            if resp is None:
                return {"url": url, "error": "Sayfa yanıtı alınamadı."}

            try:
                if resp.status_code >= 400:
                    return {"url": current_url, "error": f"Sayfa HTTP {resp.status_code} hatası döndürdü."}

                content_type = (resp.headers.get("Content-Type") or "").lower()
                if content_type and not any(
                    allowed in content_type for allowed in ("text/html", "application/xhtml", "text/plain")
                ):
                    return {
                        "url": current_url,
                        "error": f"Desteklenmeyen içerik türü ({content_type}). Yalnızca HTML/metin sayfaları okunabilir.",
                    }

                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_content(chunk_size=16384):
                    if not chunk:
                        continue
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= MAX_FETCH_BYTES:
                        break
                raw_bytes = b"".join(chunks)
                encoding = resp.encoding or "utf-8"
            finally:
                resp.close()

            if "text/plain" in content_type:
                text = raw_bytes.decode(encoding, errors="replace").strip()
                safe_max = max(500, min(int(max_chars), 12000))
                truncated = len(text) > safe_max
                if truncated:
                    text = text[:safe_max].rstrip() + "\n... [metin kısaltıldı]"
                return {"url": current_url, "title": "", "content": text, "truncated": truncated}

            extracted = extract_readable_text(raw_bytes, max_chars=max_chars)
            return {
                "url": current_url,
                "title": extracted["title"],
                "content": extracted["content"],
                "truncated": extracted["truncated"],
            }
        except requests.RequestException as exc:
            return {"url": current_url, "error": f"Sayfa indirilemedi: {exc}"}
        except Exception as exc:  # noqa: BLE001
            return {"url": current_url, "error": f"Sayfa ayrıştırılamadı: {exc}"}

    def list_past_reports(self, limit: int = 10) -> dict[str, Any]:
        items = self.storage.list_reports(limit=limit)
        return {
            "count": len(items),
            "reports": [
                {
                    "id": item["id"],
                    "title": item["title"],
                    "mode": item["mode"],
                    "created_at": item["created_at"],
                    "source_count": item["source_count"],
                }
                for item in items
            ],
        }

    def read_past_report(self, report_id: str) -> dict[str, Any]:
        rid = (report_id or "").strip()
        if not rid:
            return {"error": "report_id boş olamaz."}
        report = self.storage.get_report(rid)
        if report is None:
            return {"error": f"'{rid}' ID'li rapor bulunamadı."}
        content = report["content_md"]
        truncated = False
        if len(content) > 6000:
            content = content[:6000].rstrip() + "\n... [rapor kısaltıldı]"
            truncated = True
        return {
            "id": report["id"],
            "title": report["title"],
            "mode": report["mode"],
            "created_at": report["created_at"],
            "content_md": content,
            "truncated": truncated,
        }
