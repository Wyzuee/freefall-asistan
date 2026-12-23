# KVKK Aydınlatma Metni — Freefall Asistan

Bu aydınlatma metni, 6698 sayılı Kişisel Verilerin Korunması Kanunu ("KVKK") kapsamında, **Freefall Asistan** uygulamasını ("Uygulama") kullanan kişilerin kişisel verilerinin işlenmesine ilişkin olarak hazırlanmıştır.

## 1. Veri Sorumlusu
Uygulama, açık kaynaklı Freefall projesinin (MIT lisansı) Türkçe sesli/yazılı asistan eklentisi olup geliştiricisi tarafından yayınlanmaktadır. İletişim: GitHub deposu üzerinden iletişim (Issues).

## 2. İşlenen Kişisel Veriler
- **Ses verisi:** Mikrofon yalnızca siz konuşurken (veya konuşma modunu açtığınızda) kaydedilir; konuşma metne dönüştürülmek üzere seçtiğiniz konuşma tanıma (STT) sağlayıcısına (varsayılan: Google Gemini) gönderilir.
- **Ekran görüntüsü:** Görev sırasında ekran görüntüsü alınır ve seçtiğiniz yapay zeka sağlayıcısına (varsayılan: evren LLM API / DeepSeek veya OpenCode'da etkin model) gönderilir.
- **Komut ve görev metni:** Yazdığınız/söylediğiniz komutlar yapay zeka sağlayıcısına gönderilir.
- **Teknik veriler:** API anahtarları yalnızca yerel bilgisayarınızda (ortam değişkeni / güvenli dosya) tutulur; Uygulama tarafından hiçbir sunucuya kaydedilmez.

## 3. İşleme Amaçları ve Hukuki Sebep
Kişisel veriler, yalnızca **sesli/yazılı komutlarınızın yapay zeka aracılığıyla bilgisayarınızda uygulanabilmesi** amacıyla, KVKK m.5/2-c (sözleşmenin ifası) ve açık rızanız (KVKK m.5/1) hukuki sebeplerine dayanarak işlenir.

## 4. Aktarım
- Ses verisi, seçtiğiniz konuşma tanıma sağlayıcısına; ekran görüntüsü ve komut metni, seçtiğiniz yapay zeka sağlayıcısına aktarılır.
- Varsayılan sağlayıcılar yurt dışında bulunabilir; bu nedenle verileriniz yurt dışına aktarılabilir. Sağlayıcıyı değiştirerek yerel/yerli bir model de seçebilirsiniz.

## 5. Saklama Süresi
Uygulama ses kaydını ve ekran görüntüsünü kalıcı olarak saklamaz; görev günlükleri yalnızca yerel bilgisayarınızda tutulur ve siz silebilirsiniz. Sağlayıcıların saklama süreleri kendi politikalarına tabidir.

## 6. İlgili Kişinin Hakları (KVKK m.11)
Verilerinizin işlenip işlenmediğini öğrenme, bilgi talep etme, düzeltme, silme/yok edilme, aktarıldığı üçüncü kişileri öğrenme ve itiraz etme haklarına sahipsiniz. Uygulamayı kaldırdığınızda yerel veriler silinir ve kapatılmış sayılır.

## 7. Onay
Bu metni okuyup **"Kabul ediyorum"** seçeneğini işaretleyerek, kişisel verilerinizin yukarıda açıklanan şekilde işlenmesine ve yurt dışındaki sağlayıcılara aktarılmasına açık rıza vermiş olursunuz. Kabul etmezseniz kuruluma devam edilmez.
