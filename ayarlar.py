"""Uygulama ayarları: config.json dosyasından okunur (yoksa varsayılanlar kullanılır).

config.ornek.json dosyasını config.json adıyla kopyalayıp düzenleyin.
config.json .gitignore içindedir; gizli anahtarları depoya koymayın.
"""
import json
import logging
import os
import secrets

KOK = os.path.dirname(os.path.abspath(__file__))
_YOL = os.path.join(KOK, "config.json")

# config.ornek.json içindeki yer tutucu. Depoda herkese açık olduğundan anahtar olarak kullanılamaz:
# bilinen bir anahtarla oturum çerezi (session["kid"]) imzalanıp yönetici oturumu taklit edilebilirdi.
ORNEK_GIZLI_ANAHTAR = "buraya-uzun-rastgele-bir-deger-yazin"

VARSAYILAN = {
    "veritabani": os.path.join(KOK, "odeme_merkezi.db"),
    "gizli_anahtar": None,           # Flask oturum anahtarı; boşsa her açılışta rastgele üretilir
    "ilk_yonetici_sifresi": "admin", # yalnızca ilk kurulumda kullanılır, girişten sonra değiştirin
    "dis_adres": "http://localhost:5000",  # 3D Secure dönüş adresleri için
    "zamanlayici_saniye": 60,        # onaylı talimatları gönderme / durum sorgulama aralığı
    "webhook_zaman_asimi": 10,
    "dort_goz": True,               # talimatı oluşturan kişi kendi talimatını onaylayamaz
}


def yukle() -> dict:
    ayar = dict(VARSAYILAN)
    if os.path.exists(_YOL):
        with open(_YOL, encoding="utf-8") as f:
            ayar.update(json.load(f))
    if ayar["gizli_anahtar"] == ORNEK_GIZLI_ANAHTAR:
        logging.getLogger(__name__).warning(
            "config.json içindeki gizli_anahtar örnek değerinde bırakılmış; yok sayıldı ve rastgele bir anahtar "
            "üretildi (oturumlar her açılışta düşer). Uzun, rastgele bir değer yazın.")
        ayar["gizli_anahtar"] = None
    if not ayar["gizli_anahtar"]:
        ayar["gizli_anahtar"] = secrets.token_hex(32)
    return ayar


AYAR = yukle()
