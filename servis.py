"""İş kuralları: ödeme talimatı yaşam döngüsü, banka senkronizasyonu, mutabakat,
sanal POS işlemleri ve webhook bildirimleri.

Fonksiyonlar bir sqlite3 bağlantısı (con) alır; böylece hem web isteği içinde
hem de arka plandaki zamanlayıcı iş parçacığında kullanılabilir.
"""
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from datetime import date, datetime, timedelta

import requests

import db
from adaptorler import AdaptorHatasi, hesap_adaptoru, pos_adaptoru
from ayarlar import AYAR
from dogrulama import iban_gecerli, iban_temizle, tutar_coz

log = logging.getLogger("odeme")

TALIMAT_TURLERI = ("EFT", "HAVALE", "FAST")
FAST_LIMITI = 100000.0  # FAST sistemi tek işlem üst sınırı (TCMB güncelleyebilir)

DURUM_ADLARI = {
    "onay_bekliyor": ("Onay bekliyor", "warning"),
    "onaylandi": ("Onaylandı", "info"),
    "gonderildi": ("Bankaya gönderildi", "primary"),
    "basarili": ("Başarılı", "success"),
    "hatali": ("Hatalı", "danger"),
    "reddedildi": ("Reddedildi", "secondary"),
    "iptal": ("İptal", "secondary"),
    # POS
    "baslatildi": ("Başlatıldı", "warning"),
    "basarisiz": ("Başarısız", "danger"),
    "iade": ("İade edildi", "secondary"),
    "kismi_iade": ("Kısmi iade", "info"),
}


def simdi():
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def referans_uret(on_ek="ODM"):
    """Ör. ODM261208A1B2C3D4 (önek + YYAAGG + rastgele)."""
    gun = date.today().isoformat().replace("-", "")[2:]
    return f"{on_ek}{gun}{secrets.token_hex(4).upper()}"


# ============================================================ Webhook

def webhook_gonder(con, olay: str, veri: dict):
    """Abone sistemlere (ERP vb.) imzalı JSON bildirim gönderir. Gövdenin HMAC-SHA256
    imzası X-Imza başlığındadır; alıcı aynı paylaşılan anahtarla doğrulamalıdır."""
    kancalar = con.execute("SELECT * FROM webhooklar WHERE aktif = 1").fetchall()
    hedefler = [k for k in kancalar if k["olaylar"] == "*" or olay in k["olaylar"].split(",")]
    if not hedefler:
        return
    govde = json.dumps({"olay": olay, "zaman": simdi(), "veri": veri}, ensure_ascii=False, default=str)
    zaman_asimi = AYAR["webhook_zaman_asimi"]

    def _gonder(url, anahtar):
        imza = hmac.new(anahtar.encode(), govde.encode("utf-8"), hashlib.sha256).hexdigest()
        for deneme in range(3):
            try:
                r = requests.post(url, data=govde.encode("utf-8"), timeout=zaman_asimi,
                                  headers={"Content-Type": "application/json", "X-Olay": olay, "X-Imza": imza})
                if r.status_code < 300:
                    return
            except requests.RequestException as e:
                log.warning("Webhook %s gönderilemedi: %s", url, e)
            time.sleep(2 ** deneme)

    for k in hedefler:
        threading.Thread(target=_gonder, args=(k["url"], k["gizli_anahtar"]), daemon=True).start()


# ============================================================ Ödeme talimatları

def talimat_sozluk(satir):
    return {k: satir[k] for k in satir.keys()}


def harici_id_al(veri: dict):
    """ERP belge/sipariş numarasını metin olarak döndürür, boşsa None.

    API'den sayı olarak gelen numaralar ({"harici_id": 1045}) .strip() çağrısında
    AttributeError verip 500 hatasına yol açıyordu. Metne çevrilince URL'deki
    /odemeler/1045 sorgusuyla da eşleşir.
    """
    return str(veri.get("harici_id") or "").strip() or None


def talimat_olustur(con, veri: dict, kullanici: str, kaynak="web"):
    """Yeni ödeme talimatı. Dönüş: (talimat_id, hatalar_listesi).
    harici_id verilmişse ve daha önce kaydedilmişse yeni kayıt açılmaz (idempotent)."""
    hatalar = []
    harici_id = harici_id_al(veri)
    if harici_id:
        mevcut = con.execute("SELECT id FROM odeme_talimatlari WHERE harici_id = ?", (harici_id,)).fetchone()
        if mevcut:
            return mevcut["id"], []

    hesap = con.execute("SELECT * FROM banka_hesaplari WHERE id = ?", (veri.get("hesap_id"),)).fetchone()
    if not hesap:
        hatalar.append("Gönderen banka hesabı bulunamadı")

    unvan, iban, alici_id = veri.get("alici_unvan"), veri.get("alici_iban"), veri.get("alici_id") or None
    if alici_id:
        alici = con.execute("SELECT * FROM alicilar WHERE id = ?", (alici_id,)).fetchone()
        if not alici:
            hatalar.append("Alıcı bulunamadı")
        else:
            unvan, iban = unvan or alici["unvan"], iban or alici["iban"]
    iban = iban_temizle(iban)
    if not (unvan or "").strip():
        hatalar.append("Alıcı unvanı zorunlu")
    if not iban_gecerli(iban):
        hatalar.append("Alıcı IBAN geçersiz")
    if hesap and iban == hesap["iban"]:
        hatalar.append("Gönderen ve alıcı hesap aynı olamaz")

    try:
        tutar = tutar_coz(veri.get("tutar"))
        if tutar <= 0:
            raise ValueError
    except (ValueError, TypeError):
        tutar = 0
        hatalar.append("Tutar sıfırdan büyük bir sayı olmalı")

    tur = (veri.get("tur") or "EFT").upper()
    if tur not in TALIMAT_TURLERI:
        hatalar.append("Tür EFT, HAVALE veya FAST olmalı")
    if tur == "FAST" and tutar > FAST_LIMITI:
        hatalar.append(f"FAST işlemleri {FAST_LIMITI:,.0f} TL'yi geçemez")

    odeme_tarihi = veri.get("odeme_tarihi") or date.today().isoformat()
    try:
        if date.fromisoformat(odeme_tarihi) < date.today():
            hatalar.append("Ödeme tarihi geçmiş bir gün olamaz")
    except ValueError:
        hatalar.append("Ödeme tarihi YYYY-AA-GG biçiminde olmalı")

    if hatalar:
        return None, hatalar

    cur = con.execute(
        """INSERT INTO odeme_talimatlari(referans, paket_id, hesap_id, alici_id, alici_unvan, alici_iban,
               tutar, doviz, aciklama, odeme_tarihi, tur, kaynak, harici_id, olusturan)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (referans_uret(), veri.get("paket_id"), hesap["id"], alici_id, unvan.strip(), iban, tutar,
         hesap["doviz"], (veri.get("aciklama") or "").strip()[:140], odeme_tarihi, tur, kaynak, harici_id,
         kullanici),
    )
    con.commit()
    db.gunluk("talimat_olusturuldu", "talimat", cur.lastrowid, f"{tutar:.2f} {hesap['doviz']} -> {unvan}",
              kullanici, con)
    return cur.lastrowid, []


def durum_degistir(con, talimat_id, yeni_durum, kullanici=None, **alanlar):
    sutunlar = {"durum": yeni_durum, "guncelleme": simdi(), **alanlar}
    con.execute(f"UPDATE odeme_talimatlari SET {', '.join(k + ' = ?' for k in sutunlar)} WHERE id = ?",
                (*sutunlar.values(), talimat_id))
    con.commit()
    db.gunluk(f"talimat_{yeni_durum}", "talimat", talimat_id, alanlar.get("hata_mesaji"), kullanici, con)
    t = con.execute("SELECT * FROM odeme_talimatlari WHERE id = ?", (talimat_id,)).fetchone()
    webhook_gonder(con, "odeme.durum", talimat_sozluk(t))


def talimat_onayla(con, talimat_id, kullanici, rol):
    t = con.execute("SELECT * FROM odeme_talimatlari WHERE id = ?", (talimat_id,)).fetchone()
    if not t:
        raise ValueError("Talimat bulunamadı")
    if t["durum"] != "onay_bekliyor":
        raise ValueError(f"{t['referans']}: yalnızca onay bekleyen talimatlar onaylanabilir")
    if rol not in ("onayci", "yonetici"):
        raise ValueError("Onay yetkiniz yok")
    if AYAR["dort_goz"] and t["olusturan"] == kullanici:
        raise ValueError(f"{t['referans']}: kendi oluşturduğunuz talimatı onaylayamazsınız (dört göz ilkesi)")
    durum_degistir(con, talimat_id, "onaylandi", kullanici, onaylayan=kullanici)


def talimat_reddet(con, talimat_id, kullanici, neden=""):
    t = con.execute("SELECT * FROM odeme_talimatlari WHERE id = ?", (talimat_id,)).fetchone()
    if not t or t["durum"] not in ("onay_bekliyor", "onaylandi"):
        raise ValueError("Yalnızca bankaya gönderilmemiş talimatlar reddedilebilir")
    durum_degistir(con, talimat_id, "reddedildi", kullanici, hata_mesaji=neden or None)


def _hesap_ve_adaptor(con, hesap_id):
    hesap = con.execute("SELECT * FROM banka_hesaplari WHERE id = ?", (hesap_id,)).fetchone()
    baglanti = con.execute("SELECT * FROM banka_baglantilari WHERE id = ?", (hesap["baglanti_id"],)).fetchone()
    if not baglanti["aktif"]:
        raise AdaptorHatasi(f"'{baglanti['ad']}' bağlantısı pasif")
    return hesap, hesap_adaptoru(baglanti)


def talimatlari_gonder(con, talimat_idleri=None):
    """Onaylanmış ve vadesi gelmiş talimatları bankaya iletir. Dönüş: (gönderilen, hatalı) sayıları."""
    sql = "SELECT * FROM odeme_talimatlari WHERE durum = 'onaylandi' AND odeme_tarihi <= ?"
    parametre = [date.today().isoformat()]
    if talimat_idleri:
        sql += f" AND id IN ({','.join('?' * len(talimat_idleri))})"
        parametre += list(talimat_idleri)
    gonderilen = hatali = 0
    for t in con.execute(sql, parametre).fetchall():
        try:
            hesap, adaptor = _hesap_ve_adaptor(con, t["hesap_id"])
            sonuc = adaptor.odeme_gonder(talimat_sozluk(t), hesap["iban"])
        except AdaptorHatasi as e:
            # Bağlantı sorunu: talimat 'onaylandi' kalır, sonraki turda yeniden denenir
            con.execute("UPDATE odeme_talimatlari SET hata_mesaji = ?, guncelleme = ? WHERE id = ?",
                        (f"Gönderim denemesi başarısız: {e}", simdi(), t["id"]))
            con.commit()
            hatali += 1
            continue
        durum_degistir(con, t["id"], sonuc.durum, "sistem",
                       banka_referans=sonuc.banka_referans or None,
                       hata_mesaji=sonuc.mesaj if sonuc.durum == "hatali" else None)
        if sonuc.durum == "hatali":
            hatali += 1
        else:
            gonderilen += 1
    return gonderilen, hatali


def durumlari_sorgula(con):
    """Bankaya gönderilmiş ama sonucu kesinleşmemiş talimatları sorgular."""
    guncellenen = 0
    for t in con.execute("SELECT * FROM odeme_talimatlari WHERE durum = 'gonderildi'").fetchall():
        try:
            hesap, adaptor = _hesap_ve_adaptor(con, t["hesap_id"])
            sonuc = adaptor.odeme_durumu(talimat_sozluk(t), hesap["iban"])
        except AdaptorHatasi as e:
            log.warning("Durum sorgulanamadı (%s): %s", t["referans"], e)
            continue
        if sonuc.durum != "gonderildi":
            durum_degistir(con, t["id"], sonuc.durum, "sistem",
                           banka_referans=sonuc.banka_referans or t["banka_referans"],
                           hata_mesaji=sonuc.mesaj if sonuc.durum == "hatali" else None)
            guncellenen += 1
    return guncellenen


# ============================================================ Hesap senkronizasyonu ve mutabakat

def hesap_senkronize(con, hesap_id, gun=7):
    """Bakiye ve son hareketleri bankadan çeker, giden ödemelerle eşleştirir.
    Dönüş: (yeni_hareket_sayisi, eşleşen_sayisi)."""
    hesap, adaptor = _hesap_ve_adaptor(con, hesap_id)
    bakiye = adaptor.bakiye(hesap["iban"])
    con.execute("UPDATE banka_hesaplari SET bakiye = ?, bakiye_zamani = ? WHERE id = ?", (bakiye, simdi(), hesap_id))
    bas = (date.today() - timedelta(days=gun)).isoformat()
    yeni = 0
    for h in adaptor.hareketler(hesap["iban"], bas, date.today().isoformat()):
        cur = con.execute(
            """INSERT OR IGNORE INTO hesap_hareketleri(hesap_id, banka_hareket_id, tarih, tutar, bakiye,
                   aciklama, karsi_iban, karsi_unvan) VALUES (?,?,?,?,?,?,?,?)""",
            (hesap_id, h["id"], h["tarih"], h["tutar"], h.get("bakiye"), h.get("aciklama"),
             iban_temizle(h.get("karsi_iban") or "") or None, h.get("karsi_unvan")),
        )
        yeni += cur.rowcount
    con.commit()
    if yeni:
        webhook_gonder(con, "hesap.hareket", {"hesap_id": hesap_id, "yeni_hareket": yeni, "bakiye": bakiye})
    return yeni, eslestir(con, hesap_id)


def eslestir(con, hesap_id):
    """Mutabakat: eşleşmemiş çıkış hareketlerini talimatlarla eşleştirir.
    Öncelik: banka referansı > açıklamadaki talimat referansı > IBAN + tutar."""
    eslesen = 0
    hareketler = con.execute(
        "SELECT * FROM hesap_hareketleri WHERE hesap_id = ? AND tutar < 0 AND eslesen_talimat_id IS NULL",
        (hesap_id,)).fetchall()
    for h in hareketler:
        adaylar = con.execute(
            """SELECT * FROM odeme_talimatlari WHERE hesap_id = ? AND durum IN ('gonderildi','basarili')
               AND id NOT IN (SELECT eslesen_talimat_id FROM hesap_hareketleri WHERE eslesen_talimat_id IS NOT NULL)""",
            (hesap_id,)).fetchall()
        secilen = next((t for t in adaylar if t["banka_referans"] and t["banka_referans"] == h["banka_hareket_id"]), None)
        secilen = secilen or next((t for t in adaylar if t["referans"] in (h["aciklama"] or "")), None)
        secilen = secilen or next((t for t in adaylar if t["alici_iban"] == h["karsi_iban"]
                                   and abs(t["tutar"] + h["tutar"]) < 0.005), None)
        if not secilen:
            continue
        con.execute("UPDATE hesap_hareketleri SET eslesen_talimat_id = ? WHERE id = ?", (secilen["id"], h["id"]))
        con.commit()
        if secilen["durum"] == "gonderildi":
            durum_degistir(con, secilen["id"], "basarili", "mutabakat")
        eslesen += 1
    return eslesen


# ============================================================ Sanal POS

def pos_islem_olustur(con, veri: dict):
    """Ödeme linki / ödeme sayfası için POS işlemi açar. Dönüş: (siparis_no, hatalar)."""
    hatalar = []
    baglanti = con.execute("SELECT * FROM banka_baglantilari WHERE id = ? AND tur = 'pos' AND aktif = 1",
                           (veri.get("baglanti_id"),)).fetchone()
    if not baglanti:
        hatalar.append("Aktif bir sanal POS bağlantısı seçin")
    try:
        tutar = tutar_coz(veri.get("tutar"))
        if tutar <= 0:
            raise ValueError
    except (ValueError, TypeError):
        tutar = 0
        hatalar.append("Tutar sıfırdan büyük olmalı")
    try:
        taksit = int(veri.get("taksit") or 1)
        if not 1 <= taksit <= 12:
            raise ValueError
    except ValueError:
        taksit = 1
        hatalar.append("Taksit 1 ile 12 arasında olmalı")
    harici_id = harici_id_al(veri)
    if harici_id and not hatalar:
        mevcut = con.execute("SELECT siparis_no FROM pos_islemleri WHERE harici_id = ? AND durum = 'baslatildi'",
                             (harici_id,)).fetchone()
        if mevcut:
            return mevcut["siparis_no"], []
    if hatalar:
        return None, hatalar
    siparis_no = referans_uret("POS")
    con.execute(
        """INSERT INTO pos_islemleri(siparis_no, baglanti_id, tutar, doviz, taksit, musteri_ad, musteri_eposta,
               aciklama, harici_id, donus_url) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (siparis_no, baglanti["id"], tutar, (veri.get("doviz") or "TRY").upper(), taksit,
         veri.get("musteri_ad"), veri.get("musteri_eposta"), veri.get("aciklama"), harici_id,
         veri.get("donus_url")),
    )
    con.commit()
    return siparis_no, []


def pos_guncelle(con, islem_id, olay, **alanlar):
    alanlar["guncelleme"] = simdi()
    con.execute(f"UPDATE pos_islemleri SET {', '.join(k + ' = ?' for k in alanlar)} WHERE id = ?",
                (*alanlar.values(), islem_id))
    con.commit()
    db.gunluk(olay, "pos", islem_id, alanlar.get("hata_mesaji"), None, con)
    i = con.execute("SELECT * FROM pos_islemleri WHERE id = ?", (islem_id,)).fetchone()
    webhook_gonder(con, "pos.durum", {k: i[k] for k in i.keys() if k != "ek_veri"})


def pos_donus_isle(con, islem, form: dict):
    """Bankadan gelen 3D dönüşünü işler. Aynı işlem için ikinci dönüş yok sayılır."""
    if islem["durum"] != "baslatildi":
        return islem["durum"] == "basarili"
    baglanti = con.execute("SELECT * FROM banka_baglantilari WHERE id = ?", (islem["baglanti_id"],)).fetchone()
    try:
        sonuc = pos_adaptoru(baglanti).donus_dogrula(dict(islem), form)
    except AdaptorHatasi as e:
        pos_guncelle(con, islem["id"], "pos_basarisiz", durum="basarisiz", hata_mesaji=str(e))
        return False
    if sonuc.basarili:
        pos_guncelle(con, islem["id"], "pos_basarili", durum="basarili", banka_referans=sonuc.banka_referans,
                     yetki_kodu=sonuc.yetki_kodu, kart_maske=sonuc.kart_maske or None,
                     ek_veri=json.dumps(sonuc.ek_veri), hata_mesaji=None)
    else:
        pos_guncelle(con, islem["id"], "pos_basarisiz", durum="basarisiz", hata_mesaji=sonuc.mesaj,
                     kart_maske=sonuc.kart_maske or None)
    return sonuc.basarili


def pos_iade(con, islem, tutar, kullanici):
    if islem["durum"] not in ("basarili", "kismi_iade"):
        raise ValueError("Yalnızca başarılı işlemler iade edilebilir")
    kalan = round(islem["tutar"] - islem["iade_tutari"], 2)
    if not 0 < tutar <= kalan:
        raise ValueError(f"İade tutarı 0 ile {kalan:.2f} arasında olmalı")
    baglanti = con.execute("SELECT * FROM banka_baglantilari WHERE id = ?", (islem["baglanti_id"],)).fetchone()
    sonuc = pos_adaptoru(baglanti).iade(dict(islem), tutar)
    if not sonuc.basarili:
        raise ValueError(sonuc.mesaj)
    toplam = round(islem["iade_tutari"] + tutar, 2)
    pos_guncelle(con, islem["id"], "pos_iade", iade_tutari=toplam,
                 durum="iade" if abs(toplam - islem["tutar"]) < 0.005 else "kismi_iade")
    db.gunluk("pos_iade", "pos", islem["id"], f"{tutar:.2f} iade - {sonuc.banka_referans}", kullanici, con)


def pos_iptal(con, islem, kullanici):
    if islem["durum"] != "basarili":
        raise ValueError("Yalnızca başarılı ve iade görmemiş işlemler iptal edilebilir")
    baglanti = con.execute("SELECT * FROM banka_baglantilari WHERE id = ?", (islem["baglanti_id"],)).fetchone()
    sonuc = pos_adaptoru(baglanti).iptal(dict(islem))
    if not sonuc.basarili:
        raise ValueError(sonuc.mesaj)
    pos_guncelle(con, islem["id"], "pos_iptal", durum="iptal")
    db.gunluk("pos_iptal", "pos", islem["id"], None, kullanici, con)


# ============================================================ Zamanlayıcı

def zamanlayici_turu():
    """Tek tur: onaylıları gönder, durumları sorgula, hesapları senkronize et."""
    con = db.ham_baglanti()
    try:
        g, h = talimatlari_gonder(con)
        d = durumlari_sorgula(con)
        for hesap in con.execute(
                """SELECT h.id FROM banka_hesaplari h JOIN banka_baglantilari b ON b.id = h.baglanti_id
                   WHERE b.aktif = 1""").fetchall():
            try:
                hesap_senkronize(con, hesap["id"])
            except AdaptorHatasi as e:
                log.warning("Hesap senkronize edilemedi (%s): %s", hesap["id"], e)
        if g or h or d:
            log.info("Zamanlayıcı turu - gönderilen: %s, hatalı: %s, güncellenen: %s", g, h, d)
    finally:
        con.close()


def zamanlayici_baslat():
    aralik = int(AYAR["zamanlayici_saniye"])
    if aralik <= 0:
        return

    def _dongu():
        while True:
            try:
                zamanlayici_turu()
            except Exception:  # noqa: BLE001 - döngü hiçbir hatada durmamalı
                log.exception("Zamanlayıcı turunda hata")
            time.sleep(aralik)

    threading.Thread(target=_dongu, name="zamanlayici", daemon=True).start()
