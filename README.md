# Otonom Web Araştırma Ajanı (Ollama / Gemini / Groq)

Her konuda otonom web araştırması yapabilen, **otomatik mod algılama** (`Yaratıcı & Hikaye`, `Genel Derin Araştırma`, `Ürün Karşılaştırma`, `Rakip & Pazar Analizi`, `Haber & Trend Özeti`), **çoklu LLM sağlayıcı** (**Google Gemini API**, **Groq API**, yerel **Ollama**) ve **iki ayrı canlı arayüz** (`Ajan Arayüzü` + `Live Machine · Mission Control`) sunan AI Agent projesidir.

## İki Ayrı Arayüz
- **Ajan Arayüzü (`/`):** Sade kullanım ekranı; yazdığın isteğe göre modu otomatik seçer, kısa yanıtları otomatik derinleştirir, raporları Markdown/HTML indirmeni sağlar.
- **Live Machine · Mission Control (`/mission-control`):** Canlı fabrika görünümü; `Web Arayüzü → AGENT LOOP ⇄ GUARDRAILS → 6 Araç Kartı` arasında canlı akan SVG kablolar, 8 KPI, `Hatalar ve Ajanın Tepkisi (RECOVERED)`, **`▶ Replay (1x/2x/4x)`**, konsol logları ve Tool I/O JSON inceleyici.

---

## 1. Kendi Bilgisayarında Çalıştırma

### En Kolay Yol (Tek Tık)
Proje klasöründeki **`baslat.bat`** dosyasına çift tıkla — Python'u otomatik bulur, sunucuyu başlatır ve tarayıcıda hem Ajan hem Mission Control sekmelerini açar.

### Terminalden Çalıştırma
```powershell
cd "C:\Users\RAVAD EL ALAVİ\.gemini\antigravity\scratch\web-research-agent"
python run_web.py --open-browser
```

---

## 2. Render'a Yayınlama (7/24 Canlı Link — Hoca Her Yerden Açabilsin)

> **Not:** Bulut sunucusunda yerel Ollama bulunmaz; bunun yerine ücretsiz **Google Gemini API** (`https://aistudio.google.com/apikey`) veya **Groq API** (`https://console.groq.com/keys`) anahtarı kullanılır. `.gitignore` dosyası yerel `data/` ve `.env` dosyalarını GitHub'a yüklenmekten otomatik korur.

### Adım 1: Projeyi GitHub'a Yükle
1. https://github.com/new adresinde boş bir repo aç (ör. `web-research-agent`).
2. Proje klasöründe şu komutları çalıştır:
```powershell
cd "C:\Users\RAVAD EL ALAVİ\.gemini\antigravity\scratch\web-research-agent"
git init
git add .
git commit -m "Initial commit: Web Research Agent + Mission Control"
git branch -M main
git remote add origin https://github.com/KULLANICI_ADIN/web-research-agent.git
git push -u origin main
```

### Adım 2: Render'da Web Service Oluştur
1. https://render.com hesabına gir → **New + → Web Service** (veya **Blueprint** ile `render.yaml` otomatik algılanır).
2. Az önce oluşturduğun `web-research-agent` GitHub reposunu seç.
3. Ayarlar (`render.yaml` hazırdır, manuel kurarsan):
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python -m uvicorn web.server:create_app --factory --host 0.0.0.0 --port $PORT`
   - **Health Check Path:** `/healthz`
   - **Instance Type:** `Free`

### Adım 3: Ortam Değişkenlerini (Environment Variables) Ekle
Render panelindeki **Environment** bölümüne ekle:
- `DEFAULT_PROVIDER` = `gemini` *(veya `groq`)*
- `GEMINI_API_KEY` = *(Google AI Studio ücretsiz anahtarın)*
- `GROQ_API_KEY` = *(isteğe bağlı, Groq ücretsiz anahtarın)*

### Adım 4: Paylaşılacak İki Link
Deploy tamamlanınca (2-3 dk sürer):
- **Ajan Arayüzü:** `https://<uygulama-adin>.onrender.com/`
- **Live Machine · Mission Control:** `https://<uygulama-adin>.onrender.com/mission-control`

*(Render ücretsiz planında 15 dk işlem olmazsa uyur; linke ilk tıklandığında ~30–50 sn içinde tekrar uyanır. Ayrıca ücretsiz planda SQLite veritabanı her yeniden başlatmada sıfırlanabilir.)*

---

## 3. Terminal (CLI) ve Testler

```powershell
# Etkileşimli terminal modu
python cli.py

# Tekli sorgu (mod otomatik algılanır)
python cli.py "Kara delikler nasıl oluşur? Ayrıntılı anlat" --provider gemini

# Otomatik testler
python -m unittest discover -s tests -v
```
