"""Adaptör kaydı. Yeni bir banka eklemek için sınıfı yazıp aşağıdaki sözlüklere ekleyin."""
import json

from .banksoft import BanksoftHesap
from .iyzico import IyzicoPos
from .nestpay import NestPayPos
from .simulasyon import SimulasyonHesap, SimulasyonPos
from .temel import AdaptorHatasi, OdemeSonucu, PosSonucu  # noqa: F401

HESAP_ADAPTORLERI = {
    "simulasyon": SimulasyonHesap,
    "banksoft": BanksoftHesap,
}

POS_ADAPTORLERI = {
    "simulasyon": SimulasyonPos,
    "nestpay": NestPayPos,
    "iyzico": IyzicoPos,
}


def _ayarlar(baglanti):
    try:
        return json.loads(baglanti["ayarlar"] or "{}")
    except ValueError as e:
        raise AdaptorHatasi(f"Bağlantı ayarları geçerli JSON değil: {e}") from e


def hesap_adaptoru(baglanti):
    sinif = HESAP_ADAPTORLERI.get(baglanti["adaptor"])
    if not sinif or baglanti["tur"] != "hesap":
        raise AdaptorHatasi(f"'{baglanti['adaptor']}' hesap adaptörü bulunamadı")
    return sinif(_ayarlar(baglanti))


def pos_adaptoru(baglanti):
    sinif = POS_ADAPTORLERI.get(baglanti["adaptor"])
    if not sinif or baglanti["tur"] != "pos":
        raise AdaptorHatasi(f"'{baglanti['adaptor']}' POS adaptörü bulunamadı")
    return sinif(_ayarlar(baglanti))


def adaptor_listesi():
    """Arayüzdeki bağlantı formu için: [(tur, anahtar, ad, ayar_alanlari), ...]"""
    return ([("hesap", k, v.AD, v.AYAR_ALANLARI) for k, v in HESAP_ADAPTORLERI.items()]
            + [("pos", k, v.AD, v.AYAR_ALANLARI) for k, v in POS_ADAPTORLERI.items()])
