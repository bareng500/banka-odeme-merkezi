# Banka Ödeme Merkezi

Kurumsal ödemelerin bankalar üzerinden yürütüldüğü açık kaynak bir **banka entegrasyon servisi ve web uygulaması**.
Banksoft benzeri banka entegrasyon ürünlerinin yaptığı işleri tek bir yerde toplar:

- **Giden ödemeler (EFT / havale / FAST):** talimat girişi, dört göz ilkesiyle onay, bankaya otomatik gönderim, durum takibi
- **Hesap entegrasyonu:** bakiye ve hesap hareketi çekme, giden ödemelerle otomatik **mutabakat**
- **Sanal POS:** 3D Secure ile kartlı tahsilat, ödeme linki, iade ve iptal (NestPay, iyzico)
- **ERP entegrasyonu:** REST API, CSV ile toplu yükleme, imzalı webhook bildirimleri

Bankalar arası farklar **adaptör** katmanında tutulur. Uygulamanın geri kalanı yalnızca ortak arayüzü bilir.
Kutudan çıktığı haliyle bir **Simülasyon Bankası** ile çalışır, böylece gerçek banka bağlantısı olmadan tüm akışlar denenebilir.

> Python 3.10+, Flask ve SQLite kullanır. Arayüz Bootstrap 5 ile yazılmıştır, ek bir derleme adımı gerekmez.

---

## Özellikler

### Ödeme talimatları
- Tekil talimat girişi; kayıtlı alıcı seçimi; istemci ve sunucu tarafında **IBAN mod-97** kontrolü; IBAN'dan banka adı tespiti
- **CSV ile toplu yükleme** (`;` `,` veya sekme ayracı, UTF-8 ve Windows-1254). Her yükleme bir "paket" olarak izlenir
- **Dört göz ilkesi:** talimatı giren kişi kendi talimatını onaylayamaz (ayarla kapatılabilir)
- Roller: **Hazırlayıcı** (talimat girer), **Onaycı** (onaylar, bankaya gönderir, iade eder), **Yönetici** (her şey)
- İleri tarihli ödeme: onaylı talimat, ödeme tarihi geldiğinde zamanlayıcı tarafından bankaya iletilir
- Yaşam döngüsü: `onay_bekliyor → onaylandi → gonderildi → basarili | hatali`, ayrıca `reddedildi` ve `iptal`
- Bağlantı hatasında talimat kaybolmaz; `onaylandi` durumunda kalır ve sonraki turda yeniden denenir
- **Harici belge no (idempotency):** ERP'den aynı belge iki kez gelirse ikinci talimat açılmaz
- FAST tutar sınırı kontrolü; geçmiş tarihli ödeme engeli
- Filtreleme ve banka internet şubesine yüklenebilecek / Excel'de açılabilecek **CSV dışa aktarma**

### Hesaplar ve mutabakat
- Bağlantı başına birden fazla hesap (TRY/USD/EUR)
- Bakiye ve son 7 günün hareketlerini bankadan çekme (elle veya zamanlayıcıyla)
- **Otomatik eşleştirme:** banka referansı → açıklamadaki talimat referansı → IBAN + tutar sırasıyla
- Eşleşen hareket, `gonderildi` durumundaki talimatı `basarili` yapar. Eşleşmemiş çıkışlar ayrıca listelenir

### Sanal POS
- Müşteriye gönderilebilen **ödeme linki** ve barındırılan (hosted) ödeme sayfası
- **3D Secure** akışı, taksit, tam ve kısmi **iade**, gün sonu öncesi **iptal**
- Kart numarası **hiçbir zaman saklanmaz**; yalnızca maskeli hali (`454360******1234` gibi) tutulur
- NestPay (3D Pay) modelinde kart bilgisi tarayıcıdan doğrudan bankaya gider, sunucumuza hiç uğramaz
- Banka dönüşleri imza (hash) ile doğrulanır. Aynı işleme gelen ikinci dönüş yok sayılır

### Entegrasyon
- **REST API** (`/api/v1`), API anahtarıyla erişim. Anahtarlar veritabanında SHA-256 özeti olarak saklanır
- **Webhook:** `odeme.durum`, `pos.durum` ve `hesap.hareket` olayları, gövde **HMAC-SHA256** ile imzalanır (`X-Imza`)
- Uygulama içinde API dokümanı sayfası

### Güvenlik ve izlenebilirlik
- Oturum tabanlı giriş, parola özetleri (Werkzeug), tüm formlarda **CSRF** koruması
- Her durum değişikliği, giriş ve yönetim işlemi **işlem günlüğüne** yazılır (kim, ne zaman, ne yaptı)
- Gizli anahtarlar `config.json` dosyasında durur. Bu dosya `.gitignore` içindedir

---

## Desteklenen bankalar / adaptörler

| Adaptör | Tür | Kapsam |
|---|---|---|
| `simulasyon` | Hesap + POS | Gerçek banka olmadan tüm akışları dener. Belirli bir oranda hatalı sonuç üretir. 3D Secure SMS ekranını taklit eder |
| `banksoft` | Hesap | **Banksoft ve benzeri banka entegrasyon servisleri için REST köprüsü.** Uç noktalar, alan adları ve durum kodları ayarlardan okunur |
| `nestpay` | POS | Asseco NestPay / EST 3D Pay, hash ver3 (SHA-512). **Akbank, İş Bankası, Halkbank, Ziraat Bankası, TEB, Şekerbank** vb. |
| `iyzico` | POS | iyzico 3D Secure, IYZWSv2 imzalama, iade ve iptal |

### Banksoft hakkında
Banksoft gibi ürünler, birçok bankanın kurumsal kanallarını (host-to-host, web servis, SFTP) tek bir API arkasında toplar.
Bu ürünlerin API sözleşmesi **herkese açık değildir**, müşteriye özel olarak paylaşılır. Bu yüzden `banksoft`
adaptörü belirli bir sürüme sabitlenmemiştir. Size verilen entegrasyon dokümanındaki yolları ve alan adlarını
bağlantı ayarlarına yazarsınız:

```json
{
  "temel_url": "https://banksoft.sirketiniz.local/api",
  "kimlik_dogrulama": "bearer",
  "token_yolu": "/auth/token",
  "kullanici": "entegrasyon",
  "sifre": "********",
  "yollar": {
    "odeme":   "/payments",
    "durum":   "/payments/{banka_referans}",
    "bakiye":  "/accounts/{iban}/balance",
    "hareket": "/accounts/{iban}/transactions?from={baslangic}&to={bitis}"
  },
  "alanlar": { "tutar": "amount", "alici_iban": "receiverIban", "alici_unvan": "receiverName" },
  "durum_eslesme": { "SUCCESS": "basarili", "PENDING": "gonderildi", "REJECTED": "hatali" }
}
```

`kimlik_dogrulama` için `bearer` (kullanıcı/şifre ile token), `basic` veya `apikey` (`X-Api-Key` başlığı) seçilebilir.
Tanımlanmayan alanlar için varsayılan adlar kullanılır (bkz. [`adaptorler/banksoft.py`](adaptorler/banksoft.py)).
Aynı adaptör, benzer REST arayüzü sunan başka bir entegrasyon servisine ya da bankanın kendi kurumsal API'sine de bağlanabilir.

### Yeni banka eklemek
1. `adaptorler/` altına `HesapAdaptoru` veya `PosAdaptoru` sınıfından türeyen bir sınıf yazın ([`adaptorler/temel.py`](adaptorler/temel.py))
2. `adaptorler/__init__.py` içindeki `HESAP_ADAPTORLERI` veya `POS_ADAPTORLERI` sözlüğüne ekleyin
3. Yönetim → Banka bağlantıları ekranından bağlantıyı oluşturun

---

## Kurulum

```bash
git clone https://github.com/bareng500/banka-odeme-merkezi.git
cd banka-odeme-merkezi
python -m venv .venv
# Windows: .venv\Scripts\activate   |   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp config.ornek.json config.json   # Windows: copy config.ornek.json config.json
python app.py
```

Çalıştırmadan önce `config.json` içindeki `gizli_anahtar` değerini uzun, rastgele bir değerle değiştirin
(ör. `python -c "import secrets; print(secrets.token_hex(32))"` çıktısı). Örnek dosyadaki değer herkese açık olduğundan
yok sayılır; yerine her açılışta yeni anahtar üretilir ve oturumlar düşer.

Tarayıcıda `http://localhost:5000` adresini açın. İlk giriş: **admin / admin**. Girişten hemen sonra şifreyi değiştirin.

İlk çalıştırmada veritabanı oluşturulur. İçine bir Simülasyon Bankası hesabı (250.000 TL bakiye) ve bir Simülasyon Sanal POS eklenir.

### Ayarlar (`config.json`)

| Anahtar | Açıklama | Varsayılan |
|---|---|---|
| `veritabani` | SQLite dosya yolu | `odeme_merkezi.db` |
| `gizli_anahtar` | Oturum ve simülasyon imzası için uzun rastgele değer | Boşsa ya da örnek dosyadaki değerde bırakılırsa her açılışta üretilir (oturumlar düşer) |
| `ilk_yonetici_sifresi` | Yalnızca ilk kurulumda `admin` kullanıcısına verilir | `admin` |
| `dis_adres` | Uygulamanın dışarıdan erişilen adresi. 3D Secure dönüşleri buraya yapılır | `http://localhost:5000` |
| `zamanlayici_saniye` | Gönderim, durum sorgulama ve hesap senkronizasyonu aralığı (`0` = kapalı) | `60` |
| `webhook_zaman_asimi` | Webhook isteği zaman aşımı (sn) | `10` |
| `dort_goz` | Talimatı giren kişinin kendi talimatını onaylamasını engeller | `true` |

> Gerçek bankalarla 3D Secure kullanırken `dis_adres` bankanın erişebileceği **HTTPS** bir adres olmalıdır.
> Canlı ortamda uygulamayı bir WSGI sunucusu (ör. `waitress`, `gunicorn`) ve TLS sonlandıran bir ters vekil arkasında çalıştırın.

---

## Hızlı deneme (simülasyon)

1. **Alıcılar** sayfasından bir alıcı ekleyin (geçerli bir IBAN gerekir)
2. **Ödemeler → Yeni talimat** ile ödeme girin. Talimat "Onay bekliyor" durumuna düşer
3. Dört göz ilkesi açıksa **Yönetim** ekranından bir *Onaycı* kullanıcı açın ve onunla giriş yapıp onaylayın
4. **Bankaya gönder** düğmesine basın ya da zamanlayıcıyı bekleyin. Durum "Bankaya gönderildi" olur
5. Bir sonraki turda banka sonucu gelir: çoğu talimat "Başarılı", bir kısmı "Hatalı" olur
6. **Hesaplar → Hareketler** ekranında giden ödemelerin talimatlarla eşleştiğini görün
7. **Sanal POS** ekranından bir ödeme linki oluşturup açın. Luhn kontrolünden geçen, süresi dolmamış bir kart
   numarası girin. Simülasyon bankasının SMS ekranında onaylayın. Sonu `0002` ile biten bir numara "Yetersiz bakiye" ile reddedilir

---

## API örnekleri

```bash
# Ödeme talimatı
curl -X POST http://localhost:5000/api/v1/odemeler \
  -H "X-API-Key: bom_..." -H "Content-Type: application/json" \
  -d '{"hesap_id":1,"alici_unvan":"Örnek Tedarikçi A.Ş.","alici_iban":"TR...","tutar":12500,
       "tur":"EFT","aciklama":"Fatura 2026-145","harici_id":"ERP-0001"}'

# Durum sorgulama (referans veya harici_id ile)
curl http://localhost:5000/api/v1/odemeler/ERP-0001 -H "X-API-Key: bom_..."

# Kartlı tahsilat başlatma -> yanıttaki odeme_url müşteriye açılır
curl -X POST http://localhost:5000/api/v1/pos/odemeler \
  -H "X-API-Key: bom_..." -H "Content-Type: application/json" \
  -d '{"tutar":349.90,"taksit":3,"aciklama":"Sipariş 1045","harici_id":"WEB-1045"}'
```

Tüm uç noktalar uygulama içindeki **API** sayfasında listelenir.

### Webhook imzasını doğrulama

```python
import hmac, hashlib
beklenen = hmac.new(ANAHTAR.encode(), istek_govdesi, hashlib.sha256).hexdigest()
if not hmac.compare_digest(beklenen, basliklar["X-Imza"]):
    raise PermissionError("Geçersiz imza")
```

---

## Proje yapısı

```
banka-odeme-merkezi/
├── app.py               # Web arayüzü (Flask), oturum, yetki, CSRF, müşteri ödeme sayfası
├── api.py               # REST API v1
├── servis.py            # İş kuralları: talimat yaşam döngüsü, mutabakat, POS, webhook, zamanlayıcı
├── db.py                # SQLite şeması ve yardımcılar
├── dogrulama.py         # IBAN (mod-97), Luhn, tutar ayrıştırma, maskeleme
├── test_dogrulama.py    # dogrulama.py birim testleri: python -m unittest
├── test_ayarlar.py      # ayarlar.py birim testleri (örnek gizli anahtarın reddi)
├── ayarlar.py           # config.json okuyucu
├── adaptorler/
│   ├── temel.py         # Ortak arayüz (HesapAdaptoru, PosAdaptoru)
│   ├── simulasyon.py    # Simülasyon bankası + 3D Secure taklidi
│   ├── banksoft.py      # Banksoft / genel REST banka entegrasyonu
│   ├── nestpay.py       # NestPay 3D Pay (ver3) + XML API ile iade/iptal
│   └── iyzico.py        # iyzico 3D Secure
└── templates/           # Bootstrap 5 arayüzü
```

---

## Uyarılar

- Bu proje bir **başlangıç noktası ve referans uygulamadır**. Canlı ortamda gerçek parayla kullanmadan önce bankanızın
  test ortamında uçtan uca deneyin. Güvenlik incelemesi yaptırın ve bankanızın entegrasyon onayını alın.
- iyzico adaptöründe kart bilgisi sunucu üzerinden iletildiği için PCI DSS kapsamınız genişler.
  Bu kapsamı daraltmak istiyorsanız 3D Pay (NestPay) modelini veya ödeme kuruluşunun barındırdığı ödeme formunu tercih edin.
- Bağlantı ayarlarındaki anahtarlar veritabanında açık metin olarak durur. Veritabanı dosyasına erişimi kısıtlayın
  ve yedekleri şifreleyin.
- Banksoft, NestPay ve iyzico ilgili şirketlerin ticari markalarıdır. Bu proje onlarla bağlantılı değildir.

## Lisans

[MIT](LICENSE)
