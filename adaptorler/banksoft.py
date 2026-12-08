"""Banksoft ve benzeri banka entegrasyon servisleri için REST köprüsü.

Banksoft gibi ürünler, birden çok bankanın kurumsal kanallarını (host-to-host,
web servis, SFTP) tek bir API arkasında toplar. Bu ürünlerin API sözleşmesi
herkese açık değildir ve müşteriye özel olarak paylaşılır. Bu nedenle adaptör,
uç noktaları ve alan adlarını bağlantı ayarlarından okuyan esnek bir istemcidir:

    {
      "temel_url": "https://banksoft.sirketiniz.local/api",
      "kimlik_dogrulama": "bearer",           # bearer | basic | apikey
      "token_yolu": "/auth/token",             # bearer için (kullanici/sifre ile token alınır)
      "kullanici": "...", "sifre": "...",
      "api_anahtari": "...",                   # apikey için (X-Api-Key başlığı)
      "yollar": {
        "odeme": "/payments",
        "durum": "/payments/{banka_referans}",
        "bakiye": "/accounts/{iban}/balance",
        "hareket": "/accounts/{iban}/transactions?from={baslangic}&to={bitis}"
      },
      "alanlar": {                             # isteğe bağlı: bizim alan adımız -> karşı taraf alan adı
        "tutar": "amount", "alici_iban": "receiverIban", "alici_unvan": "receiverName"
      },
      "durum_eslesme": {                       # karşı tarafın durum kodları -> bizim durumlarımız
        "SUCCESS": "basarili", "COMPLETED": "basarili",
        "PENDING": "gonderildi", "SENT": "gonderildi",
        "FAILED": "hatali", "REJECTED": "hatali"
      },
      "dogrula_ssl": true
    }

Kendi entegrasyon dokümanınızdaki yol ve alan adlarını bu ayarlara yazmanız yeterlidir.
"""
import time

import requests

from .temel import AdaptorHatasi, HesapAdaptoru, OdemeSonucu

VARSAYILAN_YOLLAR = {
    "odeme": "/payments",
    "durum": "/payments/{banka_referans}",
    "bakiye": "/accounts/{iban}/balance",
    "hareket": "/accounts/{iban}/transactions?from={baslangic}&to={bitis}",
}

VARSAYILAN_ALANLAR = {
    "referans": "clientReference",
    "gonderen_iban": "senderIban",
    "alici_iban": "receiverIban",
    "alici_unvan": "receiverName",
    "tutar": "amount",
    "doviz": "currency",
    "aciklama": "description",
    "odeme_tarihi": "valueDate",
    "tur": "transferType",
    # yanıt alanları
    "banka_referans": "bankReference",
    "durum": "status",
    "mesaj": "message",
    "bakiye": "balance",
    "hareket_listesi": "transactions",
    "hareket_id": "id",
    "hareket_tarih": "date",
    "hareket_tutar": "amount",
    "hareket_bakiye": "balance",
    "hareket_aciklama": "description",
    "karsi_iban": "counterpartyIban",
    "karsi_unvan": "counterpartyName",
}

VARSAYILAN_DURUMLAR = {
    "SUCCESS": "basarili", "COMPLETED": "basarili", "OK": "basarili",
    "PENDING": "gonderildi", "SENT": "gonderildi", "PROCESSING": "gonderildi", "QUEUED": "gonderildi",
    "FAILED": "hatali", "REJECTED": "hatali", "ERROR": "hatali", "CANCELLED": "hatali",
}


class BanksoftHesap(HesapAdaptoru):
    AD = "Banksoft / Genel REST Banka Entegrasyonu"
    AYAR_ALANLARI = [
        ("temel_url", "Servis temel adresi", "https://banksoft.sirketiniz.local/api"),
        ("kimlik_dogrulama", "Kimlik doğrulama (bearer | basic | apikey)", "bearer"),
        ("token_yolu", "Token yolu (bearer)", "/auth/token"),
        ("kullanici", "Kullanıcı adı", ""),
        ("sifre", "Şifre", ""),
        ("api_anahtari", "API anahtarı (apikey)", ""),
    ]

    def __init__(self, ayarlar):
        super().__init__(ayarlar)
        self.yollar = {**VARSAYILAN_YOLLAR, **self.ayar("yollar", {})}
        self.alan = {**VARSAYILAN_ALANLAR, **self.ayar("alanlar", {})}
        self.durumlar = {**VARSAYILAN_DURUMLAR, **self.ayar("durum_eslesme", {})}
        self._token = None
        self._token_bitis = 0

    # ------------------------------------------------------------------ HTTP
    def _basliklar(self):
        yontem = self.ayar("kimlik_dogrulama", "bearer")
        b = {"Accept": "application/json", "Content-Type": "application/json"}
        if yontem == "apikey":
            b["X-Api-Key"] = self.ayar("api_anahtari", zorunlu=True)
        elif yontem == "bearer":
            b["Authorization"] = "Bearer " + self._token_al()
        return b

    def _token_al(self):
        if self._token and time.time() < self._token_bitis:
            return self._token
        url = self.ayar("temel_url", zorunlu=True).rstrip("/") + self.ayar("token_yolu", "/auth/token")
        try:
            r = requests.post(url, json={"username": self.ayar("kullanici", zorunlu=True),
                                         "password": self.ayar("sifre", zorunlu=True)},
                              timeout=20, verify=self.ayar("dogrula_ssl", True))
            r.raise_for_status()
            veri = r.json()
        except (requests.RequestException, ValueError) as e:
            raise AdaptorHatasi(f"Token alınamadı: {e}") from e
        self._token = veri.get("access_token") or veri.get("token")
        if not self._token:
            raise AdaptorHatasi("Token yanıtında access_token alanı yok")
        self._token_bitis = time.time() + int(veri.get("expires_in", 3000)) - 60
        return self._token

    def _istek(self, yontem, yol, **kw):
        url = self.ayar("temel_url", zorunlu=True).rstrip("/") + yol
        auth = None
        if self.ayar("kimlik_dogrulama", "bearer") == "basic":
            auth = (self.ayar("kullanici", zorunlu=True), self.ayar("sifre", zorunlu=True))
        try:
            r = requests.request(yontem, url, headers=self._basliklar(), auth=auth, timeout=30,
                                 verify=self.ayar("dogrula_ssl", True), **kw)
        except requests.RequestException as e:
            raise AdaptorHatasi(f"Servise ulaşılamadı: {e}") from e
        try:
            veri = r.json() if r.content else {}
        except ValueError:
            veri = {"message": r.text[:300]}
        if r.status_code >= 400:
            raise AdaptorHatasi(f"HTTP {r.status_code}: {veri.get(self.alan['mesaj']) or veri}")
        return veri

    def _durum(self, ham):
        return self.durumlar.get(str(ham or "").upper(), "gonderildi")

    # ------------------------------------------------------------------ İşlemler
    def odeme_gonder(self, talimat, gonderen_iban):
        a = self.alan
        govde = {
            a["referans"]: talimat["referans"],
            a["gonderen_iban"]: gonderen_iban,
            a["alici_iban"]: talimat["alici_iban"],
            a["alici_unvan"]: talimat["alici_unvan"],
            a["tutar"]: talimat["tutar"],
            a["doviz"]: talimat["doviz"],
            a["aciklama"]: talimat.get("aciklama") or "",
            a["odeme_tarihi"]: talimat["odeme_tarihi"],
            a["tur"]: talimat["tur"],
        }
        veri = self._istek("POST", self.yollar["odeme"], json=govde)
        return OdemeSonucu(self._durum(veri.get(a["durum"])), str(veri.get(a["banka_referans"]) or ""),
                           str(veri.get(a["mesaj"]) or ""))

    def odeme_durumu(self, talimat, gonderen_iban):
        yol = self.yollar["durum"].format(banka_referans=talimat.get("banka_referans") or "",
                                          referans=talimat["referans"], iban=gonderen_iban)
        veri = self._istek("GET", yol)
        a = self.alan
        return OdemeSonucu(self._durum(veri.get(a["durum"])),
                           str(veri.get(a["banka_referans"]) or talimat.get("banka_referans") or ""),
                           str(veri.get(a["mesaj"]) or ""))

    def bakiye(self, iban):
        veri = self._istek("GET", self.yollar["bakiye"].format(iban=iban))
        return float(veri.get(self.alan["bakiye"], 0))

    def hareketler(self, iban, baslangic, bitis):
        a = self.alan
        veri = self._istek("GET", self.yollar["hareket"].format(iban=iban, baslangic=baslangic, bitis=bitis))
        liste = veri if isinstance(veri, list) else veri.get(a["hareket_listesi"], [])
        return [{
            "id": str(h.get(a["hareket_id"])),
            "tarih": str(h.get(a["hareket_tarih"]))[:19].replace("T", " "),
            "tutar": float(h.get(a["hareket_tutar"], 0)),
            "bakiye": h.get(a["hareket_bakiye"]),
            "aciklama": h.get(a["hareket_aciklama"]),
            "karsi_iban": h.get(a["karsi_iban"]),
            "karsi_unvan": h.get(a["karsi_unvan"]),
        } for h in liste]
