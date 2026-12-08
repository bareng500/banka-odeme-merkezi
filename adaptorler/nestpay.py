"""NestPay (Asseco EST) sanal POS adaptörü — 3D Pay modeli, hash ver3 (SHA-512).

NestPay altyapısını kullanan bankalar: Akbank, İş Bankası, Halkbank, Ziraat Bankası,
TEB, Şekerbank, Finansbank (eski) ve diğerleri. Bankanızın size verdiği
mağaza numarası (clientid), mağaza anahtarı (storekey) ve API kullanıcısı yeterlidir.

Test ortamı:
  3D adresi : https://entegrasyon.asseco-see.com.tr/fim/est3Dgate
  API adresi: https://entegrasyon.asseco-see.com.tr/fim/api
Canlı adresleri bankanız iletir (ör. Akbank: https://www.sanalakpos.com/fim/est3Dgate).

3D Pay modelinde kart bilgileri müşterinin tarayıcısından doğrudan bankaya gider;
sunucumuz kart numarasını görmez. Banka, provizyon sonucunu imzalı olarak okUrl/failUrl
adresine POST eder.
"""
import base64
import hashlib
import secrets
import xml.etree.ElementTree as ET

import requests

from .temel import AdaptorHatasi, PosAdaptoru, PosSonucu

DOVIZ_KODLARI = {"TRY": "949", "USD": "840", "EUR": "978", "GBP": "826"}
BASARILI_MD = {"1", "2", "3", "4"}


def _kacis(deger) -> str:
    return str(deger if deger is not None else "").replace("\\", "\\\\").replace("|", "\\|")


def ver3_hash(alanlar: dict, magaza_anahtari: str) -> str:
    """Tüm alanlar (hash ve encoding hariç) anahtar adına göre, büyük/küçük harf
    duyarsız sıralanır; değerler '|' ile birleştirilir ve sona mağaza anahtarı eklenir."""
    anahtarlar = sorted((k for k in alanlar if k.lower() not in ("hash", "encoding", "countdown")),
                        key=str.lower)
    metin = "|".join(_kacis(alanlar[k]) for k in anahtarlar) + "|" + _kacis(magaza_anahtari)
    return base64.b64encode(hashlib.sha512(metin.encode("utf-8")).digest()).decode()


class NestPayPos(PosAdaptoru):
    AD = "NestPay / EST 3D Pay (Akbank, İşbank, Halkbank, Ziraat...)"
    AYAR_ALANLARI = [
        ("magaza_no", "Mağaza numarası (clientid)", ""),
        ("magaza_anahtari", "Mağaza anahtarı (storekey)", ""),
        ("api_kullanici", "API kullanıcısı (iade/iptal için)", ""),
        ("api_sifre", "API şifresi", ""),
        ("gate_url", "3D adresi", "https://entegrasyon.asseco-see.com.tr/fim/est3Dgate"),
        ("api_url", "API adresi", "https://entegrasyon.asseco-see.com.tr/fim/api"),
    ]
    MOD = "form"
    KART_ALANLARI = {"no": "pan", "ay": "Ecom_Payment_Card_ExpDate_Month",
                     "yil": "Ecom_Payment_Card_ExpDate_Year", "cvv": "cv2", "ad": "BillToName"}

    def odeme_formu(self, islem, donus_url):
        alanlar = {
            "clientid": self.ayar("magaza_no", zorunlu=True),
            "storetype": "3d_pay",
            "TranType": "Auth",
            "amount": f"{islem['tutar']:.2f}",
            "currency": DOVIZ_KODLARI.get(islem["doviz"], "949"),
            "oid": islem["siparis_no"],
            "okUrl": donus_url,
            "failUrl": donus_url,
            "rnd": secrets.token_hex(10),
            "lang": "tr",
            "Instalment": str(islem["taksit"]) if int(islem["taksit"]) > 1 else "",
            "hashAlgorithm": "ver3",
        }
        alanlar["hash"] = ver3_hash(alanlar, self.ayar("magaza_anahtari", zorunlu=True))
        return self.ayar("gate_url", "https://entegrasyon.asseco-see.com.tr/fim/est3Dgate"), alanlar

    def donus_dogrula(self, islem, form):
        gelen_hash = form.get("HASH") or form.get("hash") or ""
        beklenen = ver3_hash(form, self.ayar("magaza_anahtari", zorunlu=True))
        if not secrets.compare_digest(gelen_hash, beklenen):
            return PosSonucu(False, mesaj="Banka dönüş imzası (hash) doğrulanamadı")
        if form.get("oid") != islem["siparis_no"]:
            return PosSonucu(False, mesaj="Sipariş numarası uyuşmuyor")
        maske = form.get("maskedCreditCard") or form.get("MaskedPan") or ""
        if form.get("mdStatus") not in BASARILI_MD:
            return PosSonucu(False, kart_maske=maske,
                             mesaj=form.get("mdErrorMsg") or f"3D doğrulama başarısız (mdStatus={form.get('mdStatus')})")
        if form.get("Response") != "Approved" or form.get("ProcReturnCode") != "00":
            return PosSonucu(False, kart_maske=maske, mesaj=form.get("ErrMsg") or "Banka işlemi reddetti")
        return PosSonucu(True, form.get("TransId") or form.get("HostRefNum") or "", form.get("AuthCode") or "",
                         "Onaylandı", kart_maske=maske, ek_veri={"HostRefNum": form.get("HostRefNum")})

    # ------------------------------------------------------------------ XML API
    def _xml_istek(self, alanlar: dict) -> dict:
        kok = ET.Element("CC5Request")
        for k, v in {"Name": self.ayar("api_kullanici", zorunlu=True),
                     "Password": self.ayar("api_sifre", zorunlu=True),
                     "ClientId": self.ayar("magaza_no", zorunlu=True), **alanlar}.items():
            ET.SubElement(kok, k).text = str(v)
        govde = ET.tostring(kok, encoding="ISO-8859-9", xml_declaration=True)
        try:
            r = requests.post(self.ayar("api_url", "https://entegrasyon.asseco-see.com.tr/fim/api"),
                              data={"DATA": govde}, timeout=30)
            r.raise_for_status()
            yanit = ET.fromstring(r.content)
        except (requests.RequestException, ET.ParseError) as e:
            raise AdaptorHatasi(f"NestPay API hatası: {e}") from e
        return {c.tag: (c.text or "") for c in yanit}

    def _sonuc(self, y: dict, mesaj: str) -> PosSonucu:
        if y.get("Response") == "Approved" and y.get("ProcReturnCode") == "00":
            return PosSonucu(True, y.get("TransId", ""), y.get("AuthCode", ""), mesaj)
        return PosSonucu(False, mesaj=y.get("ErrMsg") or "Banka işlemi reddetti")

    def iade(self, islem, tutar):
        y = self._xml_istek({"Type": "Credit", "OrderId": islem["siparis_no"], "Total": f"{tutar:.2f}",
                             "Currency": DOVIZ_KODLARI.get(islem["doviz"], "949")})
        return self._sonuc(y, f"{tutar:.2f} iade edildi")

    def iptal(self, islem):
        return self._sonuc(self._xml_istek({"Type": "Void", "OrderId": islem["siparis_no"]}), "İşlem iptal edildi")
