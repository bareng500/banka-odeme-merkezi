"""ERP / muhasebe / e-ticaret sistemleri için REST API (v1).

Kimlik doğrulama: her istekte `X-API-Key` başlığı. Anahtarlar Yönetim sayfasında
oluşturulur; veritabanında yalnızca SHA-256 özeti saklanır.
"""
import hashlib
from functools import wraps

from flask import Blueprint, g, jsonify, request, url_for

import servis
from adaptorler import AdaptorHatasi
from db import baglan, sorgu

api = Blueprint("api", __name__, url_prefix="/api/v1")


def anahtar_ozet(anahtar: str) -> str:
    return hashlib.sha256(anahtar.encode()).hexdigest()


def api_anahtari_gerekli(f):
    @wraps(f)
    def sarici(*a, **kw):
        anahtar = request.headers.get("X-API-Key", "")
        kayit = sorgu("SELECT * FROM api_anahtarlari WHERE anahtar_ozet = ? AND aktif = 1",
                      (anahtar_ozet(anahtar),), tek=True) if anahtar else None
        if not kayit:
            return hata(401, "Geçersiz veya eksik API anahtarı (X-API-Key)")
        g.api_kullanici = f"api:{kayit['ad']}"
        return f(*a, **kw)
    return sarici


def hata(kod, mesaj, detay=None):
    govde = {"hata": mesaj}
    if detay:
        govde["detay"] = detay
    return jsonify(govde), kod


def talimat_json(t):
    return {
        "id": t["id"], "referans": t["referans"], "harici_id": t["harici_id"], "durum": t["durum"],
        "hesap_id": t["hesap_id"], "alici_unvan": t["alici_unvan"], "alici_iban": t["alici_iban"],
        "tutar": t["tutar"], "doviz": t["doviz"], "tur": t["tur"], "aciklama": t["aciklama"],
        "odeme_tarihi": t["odeme_tarihi"], "banka_referans": t["banka_referans"], "hata_mesaji": t["hata_mesaji"],
        "olusturma": t["olusturma"], "guncelleme": t["guncelleme"],
    }


def pos_json(i):
    return {
        "siparis_no": i["siparis_no"], "harici_id": i["harici_id"], "durum": i["durum"], "tutar": i["tutar"],
        "doviz": i["doviz"], "taksit": i["taksit"], "iade_tutari": i["iade_tutari"], "kart_maske": i["kart_maske"],
        "banka_referans": i["banka_referans"], "yetki_kodu": i["yetki_kodu"], "hata_mesaji": i["hata_mesaji"],
        "odeme_url": url_for("odeme_sayfasi", siparis_no=i["siparis_no"], _external=True),
        "olusturma": i["olusturma"], "guncelleme": i["guncelleme"],
    }


# ------------------------------------------------------------------ Ödeme talimatları

@api.post("/odemeler")
@api_anahtari_gerekli
def odeme_olustur():
    """Tek talimat (nesne) ya da toplu talimat (liste) kabul eder.
    Talimatlar 'onay_bekliyor' durumunda açılır; web arayüzünden onaylanınca bankaya gider."""
    veri = request.get_json(silent=True)
    if veri is None:
        return hata(400, "Gövde JSON olmalı")
    liste = veri if isinstance(veri, list) else [veri]
    if len(liste) > 500:
        return hata(400, "Tek istekte en fazla 500 talimat gönderilebilir")
    con = baglan()
    sonuclar, hatali = [], False
    for sira, kalem in enumerate(liste):
        if not isinstance(kalem, dict):
            sonuclar.append({"sira": sira, "hatalar": ["Her talimat bir JSON nesnesi olmalı"]})
            hatali = True
            continue
        tid, hatalar = servis.talimat_olustur(con, kalem, g.api_kullanici, kaynak="api")
        if hatalar:
            hatali = True
            sonuclar.append({"sira": sira, "harici_id": kalem.get("harici_id"), "hatalar": hatalar})
        else:
            t = sorgu("SELECT * FROM odeme_talimatlari WHERE id = ?", (tid,), tek=True)
            sonuclar.append({"sira": sira, **talimat_json(t)})
    kod = 201 if not hatali else (207 if len(liste) > 1 else 422)
    return jsonify(sonuclar if isinstance(veri, list) else sonuclar[0]), kod


@api.get("/odemeler")
@api_anahtari_gerekli
def odeme_listele():
    sql, p = "SELECT * FROM odeme_talimatlari WHERE 1=1", []
    for alan in ("durum", "harici_id", "hesap_id"):
        if request.args.get(alan):
            sql += f" AND {alan} = ?"
            p.append(request.args[alan])
    if request.args.get("baslangic"):
        sql += " AND olusturma >= ?"
        p.append(request.args["baslangic"])
    # Sayı olmayan değer 500 hatası vermesin, negatif değer de SQLite'ta "sınırsız" anlamına
    # gelip 1000'lik üst sınırı aşmasın diye limit 1..1000 aralığına sıkıştırılır.
    limit = max(1, min(request.args.get("limit", 100, type=int), 1000))
    sql += " ORDER BY id DESC LIMIT ?"
    p.append(limit)
    return jsonify([talimat_json(t) for t in sorgu(sql, p)])


@api.get("/odemeler/<referans>")
@api_anahtari_gerekli
def odeme_getir(referans):
    t = sorgu("SELECT * FROM odeme_talimatlari WHERE referans = ? OR harici_id = ?", (referans, referans), tek=True)
    return jsonify(talimat_json(t)) if t else hata(404, "Talimat bulunamadı")


@api.delete("/odemeler/<referans>")
@api_anahtari_gerekli
def odeme_iptal(referans):
    t = sorgu("SELECT * FROM odeme_talimatlari WHERE referans = ?", (referans,), tek=True)
    if not t:
        return hata(404, "Talimat bulunamadı")
    if t["durum"] != "onay_bekliyor":
        return hata(409, "Yalnızca onay bekleyen talimatlar API ile iptal edilebilir")
    servis.durum_degistir(baglan(), t["id"], "iptal", g.api_kullanici)
    return jsonify(talimat_json(sorgu("SELECT * FROM odeme_talimatlari WHERE id = ?", (t["id"],), tek=True)))


# ------------------------------------------------------------------ Hesaplar

@api.get("/hesaplar")
@api_anahtari_gerekli
def hesap_listele():
    return jsonify([{"id": h["id"], "ad": h["ad"], "iban": h["iban"], "doviz": h["doviz"], "bakiye": h["bakiye"],
                     "bakiye_zamani": h["bakiye_zamani"]}
                    for h in sorgu("SELECT * FROM banka_hesaplari ORDER BY ad")])


@api.get("/hesaplar/<int:hesap_id>/hareketler")
@api_anahtari_gerekli
def hesap_hareketleri(hesap_id):
    sql, p = "SELECT * FROM hesap_hareketleri WHERE hesap_id = ?", [hesap_id]
    if request.args.get("baslangic"):
        sql += " AND tarih >= ?"
        p.append(request.args["baslangic"])
    if request.args.get("bitis"):
        sql += " AND tarih <= ?"
        p.append(request.args["bitis"] + " 23:59:59")
    sql += " ORDER BY tarih DESC LIMIT 1000"
    return jsonify([{k: h[k] for k in h.keys()} for h in sorgu(sql, p)])


# ------------------------------------------------------------------ Sanal POS

@api.post("/pos/odemeler")
@api_anahtari_gerekli
def pos_olustur():
    """Kartlı tahsilat için ödeme sayfası açar. Yanıttaki odeme_url müşteriye yönlendirilir.
    Gövde: {baglanti_id, tutar, taksit?, doviz?, musteri_ad?, musteri_eposta?, aciklama?, harici_id?, donus_url?}"""
    veri = request.get_json(silent=True) or {}
    if not veri.get("baglanti_id"):
        ilk = sorgu("SELECT id FROM banka_baglantilari WHERE tur = 'pos' AND aktif = 1 ORDER BY id LIMIT 1", tek=True)
        veri["baglanti_id"] = ilk["id"] if ilk else None
    siparis_no, hatalar = servis.pos_islem_olustur(baglan(), veri)
    if hatalar:
        return hata(422, "Doğrulama hatası", hatalar)
    return jsonify(pos_json(sorgu("SELECT * FROM pos_islemleri WHERE siparis_no = ?", (siparis_no,), tek=True))), 201


@api.get("/pos/odemeler/<siparis_no>")
@api_anahtari_gerekli
def pos_getir(siparis_no):
    i = sorgu("SELECT * FROM pos_islemleri WHERE siparis_no = ? OR harici_id = ?", (siparis_no, siparis_no), tek=True)
    return jsonify(pos_json(i)) if i else hata(404, "İşlem bulunamadı")


@api.post("/pos/odemeler/<siparis_no>/iade")
@api_anahtari_gerekli
def pos_iade(siparis_no):
    i = sorgu("SELECT * FROM pos_islemleri WHERE siparis_no = ?", (siparis_no,), tek=True)
    if not i:
        return hata(404, "İşlem bulunamadı")
    try:
        tutar = float((request.get_json(silent=True) or {}).get("tutar") or (i["tutar"] - i["iade_tutari"]))
        servis.pos_iade(baglan(), i, round(tutar, 2), g.api_kullanici)
    except (ValueError, AdaptorHatasi) as e:
        return hata(422, str(e))
    return jsonify(pos_json(sorgu("SELECT * FROM pos_islemleri WHERE id = ?", (i["id"],), tek=True)))


@api.post("/pos/odemeler/<siparis_no>/iptal")
@api_anahtari_gerekli
def pos_iptal(siparis_no):
    i = sorgu("SELECT * FROM pos_islemleri WHERE siparis_no = ?", (siparis_no,), tek=True)
    if not i:
        return hata(404, "İşlem bulunamadı")
    try:
        servis.pos_iptal(baglan(), i, g.api_kullanici)
    except (ValueError, AdaptorHatasi) as e:
        return hata(422, str(e))
    return jsonify(pos_json(sorgu("SELECT * FROM pos_islemleri WHERE id = ?", (i["id"],), tek=True)))
