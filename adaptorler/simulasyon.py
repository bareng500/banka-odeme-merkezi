"""Simülasyon bankası.

Gerçek bir banka bağlantısı olmadan uygulamanın tüm akışlarını (onay, gönderim,
durum sorgulama, hesap hareketi eşleştirme, 3D Secure ile kartlı ödeme, iade)
denemek için kullanılır. Durum bellekte tutulur; uygulama yeniden başlayınca sıfırlanır.

Test kartları:
  * Luhn kontrolünden geçen ve son kullanma tarihi geçmemiş herhangi bir numara onaylanır
    (bankaların herkese açık test kartlarından biri kullanılabilir).
  * Sonu 0002 ile biten geçerli bir numara "Yetersiz bakiye" ile reddedilir.
"""
import hashlib
import hmac
import random
import threading
import uuid
from datetime import datetime, timedelta

from ayarlar import AYAR
from dogrulama import kart_maskele, luhn_gecerli, iban_uret
from .temel import HesapAdaptoru, OdemeSonucu, PosAdaptoru, PosSonucu

_KILIT = threading.Lock()
_HESAPLAR = {}   # iban -> {"bakiye": float, "hareketler": [..]}


def _hesap(iban, baslangic):
    with _KILIT:
        if iban not in _HESAPLAR:
            _HESAPLAR[iban] = {"bakiye": float(baslangic), "hareketler": []}
        return _HESAPLAR[iban]


def _sonuc_tutarli(referans: str, oran: float) -> bool:
    """Aynı referans için her sorguda aynı sonucu üretir."""
    n = int(hashlib.sha256(referans.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return n < oran


class SimulasyonHesap(HesapAdaptoru):
    AD = "Simülasyon Bankası (EFT/Havale)"
    AYAR_ALANLARI = [
        ("basari_orani", "Başarılı sonuçlanma oranı (0-1)", "0.9"),
        ("baslangic_bakiye", "Başlangıç bakiyesi", "250000"),
    ]

    def _oran(self):
        return float(self.ayar("basari_orani", 0.9))

    def _hesabim(self, iban):
        return _hesap(iban, self.ayar("baslangic_bakiye", 250000))

    def odeme_gonder(self, talimat, gonderen_iban):
        if talimat["tutar"] > self._hesabim(gonderen_iban)["bakiye"]:
            return OdemeSonucu("hatali", mesaj="Hesap bakiyesi yetersiz")
        ref = "SIM" + uuid.uuid4().hex[:12].upper()
        return OdemeSonucu("gonderildi", banka_referans=ref, mesaj="Banka talimatı kuyruğa aldı")

    def odeme_durumu(self, talimat, gonderen_iban):
        ref = talimat.get("banka_referans") or talimat["referans"]
        if not _sonuc_tutarli(ref, self._oran()):
            return OdemeSonucu("hatali", ref, "Alıcı IBAN karşı bankada bulunamadı (simülasyon)")
        h = self._hesabim(gonderen_iban)
        with _KILIT:
            if not any(x["id"] == ref for x in h["hareketler"]):
                h["bakiye"] = round(h["bakiye"] - talimat["tutar"], 2)
                h["hareketler"].append({
                    "id": ref,
                    "tarih": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "tutar": -talimat["tutar"],
                    "bakiye": h["bakiye"],
                    "aciklama": f"{talimat['tur']} {talimat['referans']} {talimat.get('aciklama') or ''}".strip(),
                    "karsi_iban": talimat["alici_iban"],
                    "karsi_unvan": talimat["alici_unvan"],
                })
        return OdemeSonucu("basarili", ref, "Ödeme alıcı hesaba geçti")

    def bakiye(self, iban):
        return self._hesabim(iban)["bakiye"]

    def hareketler(self, iban, baslangic, bitis):
        h = self._hesabim(iban)
        # Gerçekçi görünmesi için arada bir rastgele gelen havale üret
        if random.random() < 0.5:
            tutar = round(random.uniform(500, 25000), 2)
            with _KILIT:
                h["bakiye"] = round(h["bakiye"] + tutar, 2)
                h["hareketler"].append({
                    "id": "SIMIN" + uuid.uuid4().hex[:10].upper(),
                    "tarih": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "tutar": tutar,
                    "bakiye": h["bakiye"],
                    "aciklama": "Gelen FAST - Müşteri tahsilatı",
                    "karsi_iban": iban_uret("00046"),
                    "karsi_unvan": random.choice(["Örnek Ticaret A.Ş.", "Deneme Gıda Ltd.", "Test Yapı San."]),
                })
        bas = baslangic or "0000"
        bit = (bitis or "9999") + " 23:59:59"
        return [x for x in h["hareketler"] if bas <= x["tarih"] <= bit]


# --------------------------------------------------------------------------- POS

def _imza(*parcalar) -> str:
    metin = "|".join(str(p) for p in parcalar)
    return hmac.new(AYAR["gizli_anahtar"].encode(), metin.encode(), hashlib.sha256).hexdigest()


class SimulasyonPos(PosAdaptoru):
    AD = "Simülasyon Sanal POS (3D Secure)"
    AYAR_ALANLARI = []
    MOD = "form"
    KART_ALANLARI = {"no": "kart_no", "ay": "son_ay", "yil": "son_yil", "cvv": "cvv", "ad": "kart_sahibi"}

    def odeme_formu(self, islem, donus_url):
        tutar = f"{islem['tutar']:.2f}"
        return AYAR["dis_adres"].rstrip("/") + "/sim3d", {
            "siparis_no": islem["siparis_no"],
            "tutar": tutar,
            "donus_url": donus_url,
            "imza": _imza(islem["siparis_no"], tutar, donus_url),
        }

    def donus_dogrula(self, islem, form):
        beklenen = _imza(form.get("siparis_no"), form.get("sonuc"), form.get("kart_maske"),
                         form.get("banka_referans"), form.get("yetki_kodu"))
        if not hmac.compare_digest(beklenen, form.get("imza", "")):
            return PosSonucu(False, mesaj="Banka dönüş imzası doğrulanamadı")
        if form.get("siparis_no") != islem["siparis_no"]:
            return PosSonucu(False, mesaj="Sipariş numarası uyuşmuyor")
        if form.get("sonuc") != "onay":
            return PosSonucu(False, kart_maske=form.get("kart_maske", ""),
                             mesaj=form.get("mesaj") or "İşlem reddedildi")
        return PosSonucu(True, form["banka_referans"], form["yetki_kodu"], "Onaylandı",
                         kart_maske=form.get("kart_maske", ""))

    def iade(self, islem, tutar):
        return PosSonucu(True, "IADE" + uuid.uuid4().hex[:8].upper(), mesaj=f"{tutar:.2f} iade edildi")

    def iptal(self, islem):
        if islem["olusturma"][:10] != datetime.now().strftime("%Y-%m-%d"):
            return PosSonucu(False, mesaj="Gün sonu alınmış işlem iptal edilemez, iade yapın")
        return PosSonucu(True, islem.get("banka_referans") or "", mesaj="İşlem iptal edildi")


def sim3d_karsila(form: dict) -> dict:
    """Simülasyon bankasının 3D sayfası: kart bilgisini alır, SMS onay ekranı için bağlam üretir.
    Kart numarası saklanmaz; yalnızca maskelenmiş hali ve banka kararı sonraki adıma taşınır."""
    if not hmac.compare_digest(_imza(form.get("siparis_no"), form.get("tutar"), form.get("donus_url")),
                               form.get("imza", "")):
        raise ValueError("Geçersiz istek imzası")
    kart = form.get("kart_no", "")
    sonuc, mesaj = "onay", ""
    try:
        ay, yil = int(form.get("son_ay", 0)), int(form.get("son_yil", 0))
        yil = yil + 2000 if yil < 100 else yil
        son_gun = datetime(yil + (ay == 12), ay % 12 + 1, 1) - timedelta(days=1)
        suresi_gecti = son_gun.date() < datetime.now().date()
    except (ValueError, TypeError):
        suresi_gecti = True
    if not luhn_gecerli(kart):
        sonuc, mesaj = "red", "Kart numarası geçersiz"
    elif suresi_gecti:
        sonuc, mesaj = "red", "Kartın son kullanma tarihi geçmiş"
    elif kart.replace(" ", "").endswith("0002"):
        sonuc, mesaj = "red", "Yetersiz bakiye"
    on = {
        "siparis_no": form["siparis_no"], "tutar": form["tutar"], "donus_url": form["donus_url"],
        "kart_maske": kart_maskele(kart), "on_sonuc": sonuc, "mesaj": mesaj,
        "banka_referans": "SPOS" + uuid.uuid4().hex[:10].upper(),
        "yetki_kodu": str(random.randint(100000, 999999)),
    }
    # SMS ekranındaki gizli alanlar değiştirilemesin diye imzalanır
    on["on_imza"] = _imza(on["siparis_no"], on["on_sonuc"], on["kart_maske"], on["banka_referans"],
                          on["yetki_kodu"], on["donus_url"])
    return on


def sim3d_sonuc_alanlari(form: dict, onay: bool) -> dict:
    """SMS ekranından sonra işyerine geri gönderilecek imzalı alanlar."""
    beklenen = _imza(form.get("siparis_no"), form.get("on_sonuc"), form.get("kart_maske"),
                     form.get("banka_referans"), form.get("yetki_kodu"), form.get("donus_url"))
    if not hmac.compare_digest(beklenen, form.get("on_imza", "")):
        raise ValueError("Geçersiz istek imzası")
    sonuc = "onay" if onay and form.get("on_sonuc") == "onay" else "red"
    mesaj = "" if sonuc == "onay" else (form.get("mesaj") or "3D doğrulama müşteri tarafından iptal edildi")
    alanlar = {
        "siparis_no": form["siparis_no"], "sonuc": sonuc, "kart_maske": form.get("kart_maske", ""),
        "banka_referans": form.get("banka_referans", ""), "yetki_kodu": form.get("yetki_kodu", ""),
        "mesaj": mesaj,
    }
    alanlar["imza"] = _imza(alanlar["siparis_no"], sonuc, alanlar["kart_maske"],
                            alanlar["banka_referans"], alanlar["yetki_kodu"])
    return alanlar
