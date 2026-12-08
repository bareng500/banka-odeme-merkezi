"""Banka adaptörlerinin ortak arayüzü.

Her banka / ödeme kuruluşu için bir adaptör yazılır. Uygulamanın geri kalanı
yalnızca bu arayüzü bilir; böylece yeni bir banka eklemek için tek bir dosya
yazmak yeterlidir.

İki tür adaptör vardır:
  * HesapAdaptoru : kurumsal hesaptan EFT / havale / FAST gönderimi,
                    bakiye ve hesap hareketi sorgulama (Banksoft benzeri banka entegrasyonu)
  * PosAdaptoru   : sanal POS ile kartlı tahsilat (3D Secure), iade ve iptal
"""
from dataclasses import dataclass, field


class AdaptorHatasi(Exception):
    """Bankayla iletişimde ya da yapılandırmada oluşan hata."""


@dataclass
class OdemeSonucu:
    durum: str                 # gonderildi | basarili | hatali
    banka_referans: str = ""
    mesaj: str = ""


@dataclass
class PosSonucu:
    basarili: bool
    banka_referans: str = ""
    yetki_kodu: str = ""
    mesaj: str = ""
    kart_maske: str = ""
    ek_veri: dict = field(default_factory=dict)


class TemelAdaptor:
    #: Arayüzde gösterilecek ad
    AD = ""
    #: Bağlantı formunda istenecek ayar alanları: (anahtar, etiket, örnek/varsayılan)
    AYAR_ALANLARI: list = []

    def __init__(self, ayarlar: dict):
        self.ayarlar = ayarlar or {}

    def ayar(self, anahtar, varsayilan=None, zorunlu=False):
        deger = self.ayarlar.get(anahtar, varsayilan)
        if zorunlu and not deger:
            raise AdaptorHatasi(f"'{anahtar}' ayarı eksik. Bağlantı ayarlarını kontrol edin.")
        return deger


class HesapAdaptoru(TemelAdaptor):
    def odeme_gonder(self, talimat: dict, gonderen_iban: str) -> OdemeSonucu:
        """Talimatı bankaya iletir. Banka hemen sonuç vermiyorsa durum='gonderildi' döner."""
        raise NotImplementedError

    def odeme_durumu(self, talimat: dict, gonderen_iban: str) -> OdemeSonucu:
        """Daha önce gönderilmiş bir talimatın son durumunu sorgular."""
        raise NotImplementedError

    def bakiye(self, iban: str) -> float:
        raise NotImplementedError

    def hareketler(self, iban: str, baslangic: str, bitis: str) -> list:
        """Hesap hareketlerini döner. Her eleman:
        {id, tarih (YYYY-MM-DD HH:MM:SS), tutar (+giriş/-çıkış), bakiye, aciklama, karsi_iban, karsi_unvan}
        """
        raise NotImplementedError


class PosAdaptoru(TemelAdaptor):
    #: 'form'  : kart bilgileri müşterinin tarayıcısından doğrudan bankanın 3D sayfasına gönderilir
    #:           (NestPay 3D Pay modeli). Kart verisi sunucumuza hiç uğramaz.
    #: 'sunucu': kart bilgileri sunucudan ödeme kuruluşunun API'sine iletilir (iyzico modeli).
    MOD = "form"

    #: 'form' modunda kart alanlarının bankanın beklediği adları
    KART_ALANLARI = {"no": "pan", "ay": "ay", "yil": "yil", "cvv": "cvv", "ad": "kart_sahibi"}

    def odeme_formu(self, islem: dict, donus_url: str) -> tuple:
        """'form' modu: (banka_3d_adresi, gizli_alanlar_sozlugu) döner."""
        raise NotImplementedError

    def uc_d_baslat(self, islem: dict, kart: dict, donus_url: str) -> str:
        """'sunucu' modu: bankanın döndürdüğü 3D doğrulama HTML'ini döner."""
        raise NotImplementedError

    def donus_dogrula(self, islem: dict, form: dict) -> PosSonucu:
        """3D dönüşündeki alanları doğrular, gerekiyorsa provizyonu tamamlar."""
        raise NotImplementedError

    def iade(self, islem: dict, tutar: float) -> PosSonucu:
        raise NotImplementedError

    def iptal(self, islem: dict) -> PosSonucu:
        raise NotImplementedError
