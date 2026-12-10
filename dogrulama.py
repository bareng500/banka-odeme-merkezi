"""IBAN, kart ve tutar doğrulamaları."""
import math
import random
import re


def iban_temizle(iban: str) -> str:
    return re.sub(r"\s+", "", (iban or "")).upper()


def _mod97(metin: str) -> int:
    return int("".join(str(int(c, 36)) for c in metin)) % 97


def iban_gecerli(iban: str) -> bool:
    """ISO 13616 mod-97 kontrolü. TR IBAN'ları 26 karakterdir."""
    iban = iban_temizle(iban)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        return False
    if iban.startswith("TR") and len(iban) != 26:
        return False
    return _mod97(iban[4:] + iban[:4]) == 1


def iban_uret(banka_kodu: str = "00061") -> str:
    """Test/simülasyon için rastgele ama mod-97 açısından geçerli bir TR IBAN üretir."""
    bban = banka_kodu + "0" + "".join(random.choice("0123456789") for _ in range(16))
    kontrol = 98 - _mod97(bban + "TR00")
    return f"TR{kontrol:02d}{bban}"


def iban_bicimle(iban: str) -> str:
    iban = iban_temizle(iban)
    return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))


def iban_maskele(iban: str) -> str:
    iban = iban_temizle(iban)
    return iban[:4] + " **** **** " + iban[-4:] if len(iban) > 8 else iban


def banka_kodu(iban: str) -> str:
    """TR IBAN içindeki 5 haneli banka kodu (ör. 00062 = Garanti BBVA)."""
    iban = iban_temizle(iban)
    return iban[4:9] if iban.startswith("TR") else ""


BANKA_ADLARI = {
    "00010": "Ziraat Bankası", "00012": "Halkbank", "00015": "VakıfBank",
    "00032": "TEB", "00046": "Akbank", "00062": "Garanti BBVA",
    "00064": "İş Bankası", "00067": "Yapı Kredi", "00111": "QNB",
    "00134": "DenizBank", "00205": "Kuveyt Türk", "00206": "Türkiye Finans",
    "00209": "Ziraat Katılım", "00210": "Vakıf Katılım", "00099": "ING",
    "00059": "Şekerbank", "00123": "HSBC", "00125": "Burgan",
    "00146": "Odeabank", "00061": "Simülasyon Bankası",
}


def banka_adi(iban: str) -> str:
    return BANKA_ADLARI.get(banka_kodu(iban), "Diğer")


def luhn_gecerli(kart_no: str) -> bool:
    rakamlar = re.sub(r"\D", "", kart_no or "")
    if not 12 <= len(rakamlar) <= 19:
        return False
    toplam = 0
    for i, r in enumerate(reversed(rakamlar)):
        n = int(r)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        toplam += n
    return toplam % 10 == 0


def kart_maskele(kart_no: str) -> str:
    rakamlar = re.sub(r"\D", "", kart_no or "")
    return rakamlar[:6] + "*" * (len(rakamlar) - 10) + rakamlar[-4:] if len(rakamlar) >= 12 else ""


def tutar_coz(deger) -> float:
    """'1.234,56' veya '1234.56' biçimlerini kabul eder.

    'nan', 'inf' gibi sonlu olmayan değerler (JSON'daki NaN/Infinity dahil) ValueError fırlatır;
    aksi halde 'tutar <= 0' kontrollerinden geçip geçersiz talimat oluşturabilirlerdi.
    """
    if isinstance(deger, (int, float)):
        sonuc = round(float(deger), 2)
    else:
        s = str(deger or "").strip().replace(" ", "")
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        sonuc = round(float(s), 2)
    if not math.isfinite(sonuc):
        raise ValueError("Tutar sonlu bir sayı olmalı")
    return sonuc
