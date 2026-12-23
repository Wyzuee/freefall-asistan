# Freefall Asistan — Sesli & Yazılı Masaüstü Asistanı

[Freefall](https://github.com/walidboulanouar/freefall) projesinin (MIT) Türkçe sesli/yazılı masaüstü asistanı sürümü.
Konuş ya da yaz; yapay zeka ekranı görür, fareyi ve klavyeyi kullanır ve görevleri bilgisayarında uygular.

> 🌐 **GitHub Pages:** https://wyzuee.github.io/freefall-asistan/

## Özellikler
- 🎙 **Sesli komut:** "Freefall, Notepad'i aç ve merhaba yaz." Uyandırma kelimesi veya sürekli dinleme (Asistan modu).
- ⌨ **Yazılı komut:** Ekranın ortasındaki yarı saydam çubuk (dynamic-island tarzı) — yaz ya da 🎙 ile konuş.
- 🖱 **Fare öncelikli ajan:** Görünen link/buton/sekme/başlığa tıklar; adres çubuğuna içerik yazıp arama yapmaz; açık uygulamayı tekrar açmaz.
- 🔁 **Model seçimi + yedekleme:** OpenCode'da etkin modeli kullanır; kota/zaman aşımında aynı modeli 2 kez dener, sonra yedek modellere geçer.
- 💬 **Konuşma hafızası:** "Şunu da yap" dediğinde sıfırdan başlamaz (son görevler bağlam olarak kalır).
- 🔊 **Mikrofon paneli:** cihaz seçimi, ses seviyesi göstergesi, ses eşiği ayarı, "konuşma algılandı" göstergesi.
- 🖥 **Arka planda çalışma:** Sistem tepsisi + global kısayollar.

## Kurulum
Kurulum sihirbazı **KVKK aydınlatma metnini** gösterir; **Kabul ediyorum** işaretlenmeden kurulum devam etmez.

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy Bypass -File installer\Setup.ps1

# Sessiz kurulum (KVKK onayı açıkça verilerek)
powershell -ExecutionPolicy Bypass -File installer\Setup.ps1 -AcceptKvkk -Silent
```

Gereksinimler: Windows 10/11, Python 3.11+, git, internet.
Inno Setup ile tek dosya `.exe` üretmek için: `installer\build-payload.ps1` ardından `iscc installer\FreefallAsistan.iss`.

## API anahtarları (yalnızca yerel bilgisayarda)
- `EVREN_API_KEY` — evren LLM API (DeepSeek V4.1 Flash, görsel destekli)
- `GEMINI_API_KEY` — konuşma tanıma (STT)
- `NVIDIA_API_KEY` — Nemotron (OpenCode genel kullanım modelleri)

## Kısayollar
| Kısayol | İşlev |
|---|---|
| Ctrl+Alt+Space | Pencereyi aç / gizle |
| Ctrl+Alt+A | Asistan modu aç / kapat |
| Ctrl+Alt+S | Ekrandaki yazılı/konuşma çubuğu |
| Ctrl+Alt+Shift+M | Mikrofonu sustur / aç |
| Ctrl+Alt+D | Çalışan görevi durdur |

## KVKK
Tam metin: [KVKK.md](KVKK.md). Uygulama ses kaydını/ekran görüntüsünü kalıcı saklamaz; API anahtarları cihazdan çıkmaz.

## Lisans
MIT (upstream Freefall) — [LICENSE](LICENSE).
