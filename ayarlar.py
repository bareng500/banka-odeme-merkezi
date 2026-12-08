"""Uygulama ayarları: config.json dosyasından okunur (yoksa varsayılanlar kullanılır).

config.ornek.json dosyasını config.json adıyla kopyalayıp düzenleyin.
config.json .gitignore içindedir; gizli anahtarları depoya koymayın.
"""
import json
import os
import secrets

KOK = os.path.dirname(os.path.abspath(__file__))
_YOL = os.path.join(KOK, "config.json")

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
    if not ayar["gizli_anahtar"]:
        ayar["gizli_anahtar"] = secrets.token_hex(32)
    return ayar


AYAR = yukle()
