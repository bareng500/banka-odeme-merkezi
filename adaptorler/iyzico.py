"""iyzico ödeme kuruluşu adaptörü — 3D Secure, IYZWSv2 imzalama.

Sandbox: https://sandbox-api.iyzipay.com   (anahtarları sandbox-merchant.iyzipay.com'dan alın)
Canlı  : https://api.iyzipay.com

iyzico modelinde kart bilgileri sunucudan iyzico API'sine iletilir (MOD = 'sunucu').
Kart numarası bellekte yalnızca istek süresince tutulur, veritabanına yazılmaz.
"""
import base64
import hashlib
import hmac
import json
import secrets

import requests

from .temel import AdaptorHatasi, PosAdaptoru, PosSonucu


class IyzicoPos(PosAdaptoru):
    AD = "iyzico (3D Secure)"
    AYAR_ALANLARI = [
        ("api_anahtari", "API anahtarı", ""),
        ("gizli_anahtar", "Gizli anahtar (secret key)", ""),
        ("temel_url", "Servis adresi", "https://sandbox-api.iyzipay.com"),
        ("alici_kimlik_no", "Varsayılan alıcı kimlik no (iyzico zorunlu alan)", ""),
        ("sehir", "Varsayılan şehir", "Istanbul"),
        ("adres", "Varsayılan fatura adresi", ""),
    ]
    MOD = "sunucu"

    def _istek(self, yol: str, govde: dict) -> dict:
        api = self.ayar("api_anahtari", zorunlu=True)
        gizli = self.ayar("gizli_anahtar", zorunlu=True)
        rastgele = secrets.token_hex(8)
        ham = json.dumps(govde, separators=(",", ":"), ensure_ascii=False)
        imza = hmac.new(gizli.encode(), (rastgele + yol + ham).encode("utf-8"), hashlib.sha256).hexdigest()
        yetki = base64.b64encode(f"apiKey:{api}&randomKey:{rastgele}&signature:{imza}".encode()).decode()
        try:
            r = requests.post(self.ayar("temel_url", "https://sandbox-api.iyzipay.com").rstrip("/") + yol,
                              data=ham.encode("utf-8"), timeout=30,
                              headers={"Authorization": "IYZWSv2 " + yetki, "x-iyzi-rnd": rastgele,
                                       "Content-Type": "application/json", "Accept": "application/json"})
            return r.json()
        except (requests.RequestException, ValueError) as e:
            raise AdaptorHatasi(f"iyzico API hatası: {e}") from e

    def uc_d_baslat(self, islem, kart, donus_url):
        tutar = f"{islem['tutar']:.2f}"
        ad = (islem.get("musteri_ad") or kart.get("ad") or "Musteri").split()
        sehir = self.ayar("sehir", "Istanbul")
        adres = self.ayar("adres") or "Adres belirtilmedi"
        kimlik = self.ayar("alici_kimlik_no", zorunlu=True)
        adres_blok = {"contactName": " ".join(ad), "city": sehir, "country": "Turkey", "address": adres}
        govde = {
            "locale": "tr",
            "conversationId": islem["siparis_no"],
            "price": tutar,
            "paidPrice": tutar,
            "currency": islem["doviz"],
            "installment": int(islem["taksit"]),
            "basketId": islem["siparis_no"],
            "paymentChannel": "WEB",
            "paymentGroup": "PRODUCT",
            "callbackUrl": donus_url,
            "paymentCard": {
                "cardHolderName": kart["ad"], "cardNumber": kart["no"],
                "expireMonth": kart["ay"].zfill(2), "expireYear": kart["yil"] if len(kart["yil"]) == 4 else "20" + kart["yil"],
                "cvc": kart["cvv"], "registerCard": 0,
            },
            "buyer": {
                "id": islem.get("harici_id") or islem["siparis_no"], "name": ad[0],
                "surname": ad[-1] if len(ad) > 1 else ad[0], "identityNumber": kimlik,
                "email": islem.get("musteri_eposta") or "musteri@example.com",
                "registrationAddress": adres, "city": sehir, "country": "Turkey", "ip": kart.get("ip", "127.0.0.1"),
            },
            "shippingAddress": adres_blok,
            "billingAddress": adres_blok,
            "basketItems": [{"id": "1", "name": islem.get("aciklama") or "Ödeme", "category1": "Genel",
                             "itemType": "VIRTUAL", "price": tutar}],
        }
        y = self._istek("/payment/3dsecure/initialize", govde)
        if y.get("status") != "success":
            raise AdaptorHatasi(y.get("errorMessage") or "3D başlatılamadı")
        return base64.b64decode(y["threeDSHtmlContent"]).decode("utf-8")

    def donus_dogrula(self, islem, form):
        if form.get("conversationId") and form.get("conversationId") != islem["siparis_no"]:
            return PosSonucu(False, mesaj="Sipariş numarası uyuşmuyor")
        if form.get("status") != "success" or form.get("mdStatus") != "1":
            return PosSonucu(False, mesaj=f"3D doğrulama başarısız (mdStatus={form.get('mdStatus')})")
        # 3D doğrulandıktan sonra ödemeyi tamamla; sonuç iyzico'dan sunucu tarafında alınır
        y = self._istek("/payment/3dsecure/auth", {"locale": "tr", "conversationId": islem["siparis_no"],
                                                   "paymentId": form.get("paymentId")})
        if y.get("status") != "success":
            return PosSonucu(False, mesaj=y.get("errorMessage") or "Ödeme tamamlanamadı")
        kalem = (y.get("itemTransactions") or [{}])[0]
        maske = f"{y.get('binNumber', '')}******{y.get('lastFourDigits', '')}"
        return PosSonucu(True, str(y.get("paymentId")), str(y.get("authCode") or ""), "Onaylandı",
                         kart_maske=maske, ek_veri={"paymentTransactionId": kalem.get("paymentTransactionId")})

    def iade(self, islem, tutar):
        ek = json.loads(islem.get("ek_veri") or "{}")
        if not ek.get("paymentTransactionId"):
            raise AdaptorHatasi("İade için paymentTransactionId bulunamadı")
        y = self._istek("/payment/refund", {"locale": "tr", "conversationId": islem["siparis_no"],
                                            "paymentTransactionId": ek["paymentTransactionId"],
                                            "price": f"{tutar:.2f}", "currency": islem["doviz"]})
        if y.get("status") != "success":
            return PosSonucu(False, mesaj=y.get("errorMessage") or "İade başarısız")
        return PosSonucu(True, str(y.get("paymentTransactionId") or ""), mesaj=f"{tutar:.2f} iade edildi")

    def iptal(self, islem):
        y = self._istek("/payment/cancel", {"locale": "tr", "conversationId": islem["siparis_no"],
                                            "paymentId": islem["banka_referans"]})
        if y.get("status") != "success":
            return PosSonucu(False, mesaj=y.get("errorMessage") or "İptal başarısız")
        return PosSonucu(True, islem["banka_referans"], mesaj="İşlem iptal edildi")
