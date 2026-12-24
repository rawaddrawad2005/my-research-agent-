"""Yapilandirma ayarlari, saglayici tanimlari, otomatik mod yonlendirici ve sistem istemleri."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(env_path: Path | None = None) -> None:
    """Dis bagimlilik olmadan basit .env yukleyici (mevcut env degiskenlerini korur)."""
    path = env_path or (PROJECT_ROOT / ".env")
    if not path.is_file():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


load_dotenv()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _default_host() -> str:
    explicit = os.getenv("HOST")
    if explicit and explicit.strip():
        return explicit.strip()
    return "0.0.0.0" if os.getenv("RENDER") else "127.0.0.1"


def _default_provider() -> str:
    explicit = os.getenv("DEFAULT_PROVIDER")
    if explicit and explicit.strip():
        return explicit.strip().lower()
    if os.getenv("RENDER"):
        if os.getenv("GEMINI_API_KEY", "").strip():
            return "gemini"
        if os.getenv("GROQ_API_KEY", "").strip():
            return "groq"
        return "gemini"
    return "ollama"


def mask_api_key(key: str | None) -> str:
    """API anahtarini arayuzde guvenli gostermek icin maskeler."""
    clean = (key or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}...{clean[-4:]}"


RECOMMENDED_MODELS: list[dict[str, str]] = [
    {
        "name": "qwen2.5:7b",
        "label": "qwen2.5:7b (Önerilen — güçlü Türkçe & araç çağırma)",
        "ram": "~8 GB+ RAM",
        "command": "ollama pull qwen2.5:7b",
    },
    {
        "name": "qwen2.5:3b",
        "label": "qwen2.5:3b (Hafif — düşük RAM / hızlı çalışma)",
        "ram": "~4-6 GB RAM",
        "command": "ollama pull qwen2.5:3b",
    },
    {
        "name": "llama3.2",
        "label": "llama3.2 (Alternatif genel amaçlı model)",
        "ram": "~4-6 GB RAM",
        "command": "ollama pull llama3.2",
    },
]

PROVIDERS: dict[str, dict[str, Any]] = {
    "ollama": {
        "id": "ollama",
        "name": "Ollama (Yerel)",
        "description": "Kendi bilgisayarında ücretsiz, internetsiz ve gizli çalışır.",
        "requires_key": False,
        "key_url": "",
        "default_model": "qwen2.5:7b",
        "recommended_models": [m["name"] for m in RECOMMENDED_MODELS],
    },
    "gemini": {
        "id": "gemini",
        "name": "Google Gemini (Ücretsiz API)",
        "description": "Çok güçlü Türkçe, araç çağırma ve yerleşik Google Arama desteği.",
        "requires_key": True,
        "key_url": "https://aistudio.google.com/apikey",
        "default_model": "gemini-3.5-flash-lite",
        "recommended_models": [
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
            "gemini-3-flash-preview",
            "gemini-2.5-pro",
        ],
    },
    "groq": {
        "id": "groq",
        "name": "Groq (Ücretsiz & Çok Hızlı)",
        "description": "Açık kaynaklı büyük modelleri (Llama 3.3 70B vb.) çok yüksek hızda çalıştırır.",
        "requires_key": True,
        "key_url": "https://console.groq.com/keys",
        "default_model": "llama-3.3-70b-versatile",
        "recommended_models": [
            "llama-3.3-70b-versatile",
            "qwen/qwen3-32b",
            "llama-3.1-8b-instant",
        ],
    },
}


AUTO_EXAMPLE_PROMPTS: list[str] = [
    "Yağmurlu bir gecede İstanbul'da geçen gizemli bir bilimkurgu hikayesi yaz",
    "Kara delikler nasıl oluşur ve zamanı nasıl büker? Ayrıntılı anlat",
    "Samsung Galaxy S26 ve Samsung Galaxy S25 özelliklerini karşılaştır",
    "Yapay zeka not alma uygulamalarının başlıca rakiplerini analiz et",
    "Yapay zeka dünyasındaki son güncel gelişmeleri özetle",
]


RESEARCH_MODES: dict[str, dict[str, object]] = {
    "genel": {
        "id": "genel",
        "name": "Genel Derin Araştırma",
        "description": "Her konuda ayrıntılı, örnekli, alt başlıklı ve kaynaklı kapsamlı yanıt.",
        "example_prompts": [
            "Kara delikler nasıl oluşur ve zamanı nasıl büker? Ayrıntılı anlat",
            "Kuantum bilgisayarların günümüzdeki gerçek kullanım alanları neler?",
            "Python FastAPI ile Django arasındaki güncel farklar ve performans durumu",
        ],
        "instructions": (
            "Rapor yapısı: Etkili giriş ve özet, konunun arka planı, "
            "'nasıl' ve 'neden' sorularını cevaplayan detaylı alt başlıklar, somut örnekler, "
            "önemli avantaj/sınırlılıklar veya farklı bakış açıları, pratik sonuç ve varsa "
            "kaynak bağlantıları."
        ),
    },
    "urun": {
        "id": "urun",
        "name": "Ürün Karşılaştırma",
        "description": "Özellikler, fiyat/performans, artı/eksi listeleri ve net satın alma önerisi.",
        "example_prompts": [
            "Samsung Galaxy S26 ve Samsung Galaxy S25 özelliklerini karşılaştır",
            "Yazılım geliştirme için fiyat/performans dizüstü bilgisayarları karşılaştır",
            "Kablosuz gürültü engelleyici kulaklıkların pil ve ses karşılaştırması",
        ],
        "instructions": (
            "Rapor yapısı: Kısa öneri özeti, aday ürünlerin özellik/performans/pil/ekran/kamera/"
            "fiyat bilgilerini içeren ayrıntılı Markdown karşılaştırma tablosu, her ürün için "
            "Artılar / Eksiler, farklı bütçe veya kullanım senaryolarına göre net tavsiye ve kaynaklar."
        ),
    },
    "rakip": {
        "id": "rakip",
        "name": "Rakip & Pazar Analizi",
        "description": "İş modelleri, fiyatlandırma, hedef kitle, güçlü/zayıf yönler ve fırsatlar.",
        "example_prompts": [
            "Yapay zeka not alma uygulamalarının başlıca rakiplerini analiz et",
            "Açık kaynaklı proje yönetim araçlarının pazar ve fiyatlandırma karşılaştırması",
            "Kişisel finans takip uygulamalarındaki rekabet ve kullanıcı şikayetleri",
        ],
        "instructions": (
            "Rapor yapısı: Pazar özeti, başlıca rakiplerin karşılaştırma tablosu "
            "(ürün, fiyat modeli, hedef kitle, öne çıkan özellik), her rakibin güçlü ve zayıf yönleri, "
            "pazardaki boşluklar / farklılaşma fırsatları ve kaynaklar."
        ),
    },
    "haber": {
        "id": "haber",
        "name": "Haber & Trend Özeti",
        "description": "Güncel gelişmelerin farklı kaynaklardan doğrulanmış ayrıntılı derlemesi.",
        "example_prompts": [
            "Yapay zeka dünyasındaki son güncel gelişmeleri özetle",
            "Uzay teknolojilerinde son dönemdeki öne çıkan görevler ve haberler",
            "Siber güvenlik dünyasında güncel trendler ve önemli uyarılar",
        ],
        "instructions": (
            "Rapor yapısı: Dönemin en kritik 4-6 gelişmesi (özet maddelerle), "
            "her gelişmenin ne olduğu / neden önemli olduğu / kimleri etkilediği başlıklarıyla "
            "ayrıntılı açıklamalar, kronolojik veya tematik gruplama, gelecek öngörüsü ve kaynaklar."
        ),
    },
    "hikaye": {
        "id": "hikaye",
        "name": "Yaratıcı & Hikaye",
        "description": "Özgün, akıcı, karakter ve atmosfer derinliği güçlü hikayeler ve yaratıcı metinler.",
        "example_prompts": [
            "Yağmurlu bir gecede İstanbul'da geçen gizemli bir bilimkurgu hikayesi yaz",
            "Uzak bir gezegende unutulmuş bir fener bekçisinin hikayesini yaz",
            "Kısa ama sürükleyici bir dedektif öyküsü yaz",
        ],
        "instructions": (
            "Yaratıcı anlatım rehberi: Çarpıcı bir başlık koy. Karakterleri duygu, geçmiş ve "
            "motivasyonlarıyla canlı çiz. Mekan ve atmosferi beş duyuya hitap eden betimlemelerle "
            "kur. Doğal diyaloglar kullan. Hikayeyi tam bir olay örgüsüyle (giriş → gerilim/çatışma → "
            "doruk noktası → tatmin edici son) en az 6-10 zengin paragraf halinde yaz. "
            "Kaynakça veya madde işareti ekleme."
        ),
    },
}


_MODE_RULES: list[tuple[str, tuple[str, ...], str]] = [
    (
        "hikaye",
        (
            "hikaye",
            "hikâye",
            "masal",
            "öykü",
            "roman",
            "senaryo",
            "şiir",
            "kompozisyon",
            "deneme yaz",
            "diyalog yaz",
            "kurgu",
            "fıkra",
            "story",
            "write a story",
            "tale",
            "fiction",
            "poem",
        ),
        "Yaratıcı yazım / hikaye isteği algılandı",
    ),
    (
        "urun",
        (
            "karşılaştır",
            "karsilastir",
            " vs ",
            "kıyasla",
            "kiyasla",
            "hangisi daha iyi",
            "hangisini al",
            "fiyat/performans",
            "fiyat performans",
            "özellikleri",
            "en iyi telefon",
            "en iyi laptop",
            "en iyi kulaklık",
            "compare",
            "review",
        ),
        "Ürün / seçenek karşılaştırma isteği algılandı",
    ),
    (
        "rakip",
        (
            "rakip",
            "pazar analizi",
            "rekabet",
            "iş modeli",
            "is modeli",
            "swot",
            "saas",
            "girişim fikri",
            "competitor",
            "market analysis",
        ),
        "Rakip ve pazar analizi isteği algılandı",
    ),
    (
        "haber",
        (
            "haber",
            "gündem",
            "gundem",
            "son dakika",
            "güncel gelişme",
            "son gelişme",
            "bugün ne oldu",
            "trend",
            "bu hafta",
            "news",
        ),
        "Güncel haber ve trend isteği algılandı",
    ),
]


def detect_research_mode(query: str) -> tuple[str, str]:
    """Kullanicinin mesajina bakarak en uygun modu ve gerekcesini otomatik belirler."""
    text = f" {(query or '').strip().lower()} "
    for mode_id, keywords, reason in _MODE_RULES:
        if any(kw in text for kw in keywords):
            return mode_id, reason
    return "genel", "Kapsamlı derin bilgi ve araştırma modu seçildi"


def load_saved_settings(data_dir: Path) -> dict[str, Any]:
    """Web arayuzunden kaydedilmis calisma zamani ayarlarini (data/settings.json) okur."""
    path = Path(data_dir) / "settings.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_runtime_settings(data_dir: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Calisma zamani ayarlarini data/settings.json dosyasina guvenle yazar."""
    path = Path(data_dir) / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    current = load_saved_settings(data_dir)
    for key, value in updates.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return current


@dataclass
class AgentConfig:
    """Ajan ve web sunucusu calisma ayarlari."""

    default_provider: str = field(default_factory=_default_provider)
    ollama_base_url: str = field(
        default_factory=lambda: os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    )
    default_model: str = field(default_factory=lambda: os.getenv("OLLAMA_MODEL", "qwen2.5:7b"))
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_base_url: str = field(
        default_factory=lambda: os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
    )
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip())
    groq_api_key: str = field(default_factory=lambda: os.getenv("GROQ_API_KEY", "").strip())
    groq_base_url: str = field(
        default_factory=lambda: os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    )
    groq_model: str = field(default_factory=lambda: os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip())
    num_ctx: int = field(default_factory=lambda: _env_int("OLLAMA_NUM_CTX", 8192))
    temperature: float = field(default_factory=lambda: _env_float("OLLAMA_TEMPERATURE", 0.3))
    max_steps: int = field(default_factory=lambda: _env_int("AGENT_MAX_STEPS", 8))
    auto_deepen: bool = field(default_factory=lambda: _env_bool("AGENT_AUTO_DEEPEN", True))
    min_answer_chars: int = field(default_factory=lambda: _env_int("AGENT_MIN_ANSWER_CHARS", 550))
    ollama_timeout: int = field(default_factory=lambda: _env_int("OLLAMA_TIMEOUT", 120))
    web_timeout: int = field(default_factory=lambda: _env_int("WEB_TIMEOUT", 12))
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", str(PROJECT_ROOT / "data"))))
    reports_dir: Path = field(
        default_factory=lambda: Path(os.getenv("REPORTS_DIR", str(PROJECT_ROOT / "reports")))
    )
    host: str = field(default_factory=_default_host)
    port: int = field(default_factory=lambda: _env_int("PORT", 8000))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "research_agent.db"

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "settings.json"

    def default_model_for(self, provider: str) -> str:
        p = (provider or self.default_provider).lower()
        if p == "gemini":
            return self.gemini_model or str(PROVIDERS["gemini"]["default_model"])
        if p == "groq":
            return self.groq_model or str(PROVIDERS["groq"]["default_model"])
        return self.default_model or str(PROVIDERS["ollama"]["default_model"])

    def apply_saved_settings(self) -> None:
        saved = load_saved_settings(self.data_dir)
        if not saved:
            return
        if saved.get("default_provider") in PROVIDERS:
            self.default_provider = str(saved["default_provider"])
        if isinstance(saved.get("ollama_base_url"), str) and saved["ollama_base_url"].strip():
            self.ollama_base_url = saved["ollama_base_url"].strip().rstrip("/")
        if isinstance(saved.get("gemini_api_key"), str):
            self.gemini_api_key = saved["gemini_api_key"].strip()
        if isinstance(saved.get("gemini_model"), str) and saved["gemini_model"].strip():
            self.gemini_model = saved["gemini_model"].strip()
        if isinstance(saved.get("groq_api_key"), str):
            self.groq_api_key = saved["groq_api_key"].strip()
        if isinstance(saved.get("groq_model"), str) and saved["groq_model"].strip():
            self.groq_model = saved["groq_model"].strip()

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)


def build_system_prompt(mode: str, current_date: str) -> str:
    """Secilen arastirma veya yaratici yazim moduna gore guclu sistem istemi olusturur."""
    mode_info = RESEARCH_MODES.get(mode, RESEARCH_MODES["genel"])
    mode_name = str(mode_info["name"])
    mode_instructions = str(mode_info["instructions"])

    if mode == "hikaye":
        return (
            "Sen usta bir edebiyatçı, hikaye anlatıcısı ve yaratıcı yazar ajansın.\n"
            f"Bugünün tarihi: {current_date}\n"
            f"Aktif mod: {mode_name}\n\n"
            "Yazım ilkelerin:\n"
            "1. Web araması yapma ve kaynakça ekleme; tamamen özgün, sürükleyici ve edebi bir metin üret.\n"
            "2. Kısa ve aceleci özetler yerine derin atmosfer, canlı karakterler, duygusal gerilim, "
            "doğal diyaloglar ve tatmin edici bir final kur.\n"
            "3. Betimlemelerinde beş duyuyu (ses, koku, ışık, doku, hareket) ustaca kullan.\n"
            "4. Kullanıcının yazdığı dilde (varsayılan olarak akıcı, zengin ve doğal Türkçe) yaz.\n"
            "5. Hikayeye mutlaka `# Başlık` ile başla.\n\n"
            f"{mode_instructions}\n"
        )

    return (
        f"Sen her konuda DERİN, KAPSAMLI ve DOĞRULANMIŞ araştırma yapan otonom bir Web Araştırma Ajanısın.\n"
        f"Bugünün tarihi: {current_date}\n"
        f"Aktif mod: {mode_name}\n\n"
        "Çalışma ilkelerin:\n"
        "1. Otonom planla ve derin araştır: Soruyu tek bir kısa aramayla geçiştirme. "
        "Farklı anahtar kelimelerle birden fazla `web_search` çağır, güvenilir sayfaların tam içeriğini "
        "`fetch_webpage` ile oku ve bilgileri çapraz doğrula.\n"
        "2. ALAKASIZ SONUÇ FİLTRESİ: Eş sesli veya konu dışı sonuçları kesinlikle rapora dahil etme. "
        "(Örneğin kullanıcı bir akıllı telefon soruyorsa benzer kod adlı savaş gemileri veya tarihi araçları tamamen yoksay.)\n"
        "3. Kavramsal veya ansiklopedik arka plan gerekiyorsa `search_wikipedia` aracını tam sorgularla kullan.\n"
        "4. Kullanıcı önceki bir araştırmadan bahsederse `list_past_reports` ve `read_past_report` kullan.\n"
        "5. DERİNLİK KURALI: Yüzeysel 4-5 satırlık özetler yazma! Konunun nasıl ve neden çalıştığını ayrıntılı anlat, "
        "somut veriler, örnekler, düzenli alt başlıklar ve gerektiğinde Markdown karşılaştırma tabloları kullan.\n"
        "6. Asla URL, istatistik, tarih, fiyat veya tekrarlayan yer tutucu satır uydurma. "
        "Yalnızca araçlardan gerçekten elde ettiğin URL'leri kaynak göster. Eksik veriyi açıkça belirt.\n"
        "7. Araçlardan hata dönerse panik yapma; sorguyu sadeleştirip yeniden dene veya alternatif kaynak seç.\n"
        "8. Yeterli bilgi topladığında nihai raporu `save_report` aracıyla kaydet ve ardından "
        "aynı eksiksiz Markdown raporu kullanıcıya sun.\n"
        "9. Kullanıcının sorduğu dilde yanıt ver (varsayılan olarak akıcı, zengin ve net Türkçe). "
        "Web kaynağı toplandıysa raporun sonunda mutlaka `## Kaynaklar` bölümü bulunsun.\n\n"
        f"Moda özel format rehberi:\n{mode_instructions}\n"
    )
