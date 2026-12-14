"""Banka Ödeme Merkezi — web uygulaması.

Çalıştırma:  python app.py   (http://localhost:5000, ilk giriş: admin / admin)
"""
import csv
import io
import json
import logging
import secrets
from datetime import date
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, session,
                   url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db
import servis
from adaptorler import AdaptorHatasi, POS_ADAPTORLERI, adaptor_listesi, pos_adaptoru
from adaptorler.simulasyon import sim3d_karsila, sim3d_sonuc_alanlari
from api import anahtar_ozet, api
from ayarlar import AYAR
from dogrulama import banka_adi, iban_bicimle, iban_gecerli, iban_maskele, iban_temizle, tutar_coz

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = Flask(__name__)
app.config.update(SECRET_KEY=AYAR["gizli_anahtar"], SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=5 * 1024 * 1024)
app.teardown_appcontext(db.kapat)
app.register_blueprint(api)

ROLLER = {"yonetici": "Yönetici", "onayci": "Onaycı", "hazirlayici": "Hazırlayıcı"}
# Oturum ve CSRF kontrolü dışında kalan uç noktalar (banka dönüşleri ve müşteri ödeme sayfası)
HERKESE_ACIK = {"giris", "static", "odeme_sayfasi", "odeme_donus", "odeme_sonuc", "sim3d", "sim3d_onay"}


# ============================================================ Şablon yardımcıları

@app.template_filter("para")
def para(deger):
    try:
        return f"{float(deger):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return ""


app.jinja_env.filters.update(iban=iban_bicimle, iban_maske=iban_maskele, banka=banka_adi)


@app.context_processor
def sablon_degiskenleri():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return {"csrf_token": session["csrf"], "DURUMLAR": servis.DURUM_ADLARI, "ROLLER": ROLLER,
            "kullanici": g.get("kullanici"), "bugun": date.today().isoformat()}


# ============================================================ Oturum, yetki, CSRF

@app.before_request
def oturum_kontrol():
    if request.blueprint == "api":
        return None
    g.kullanici = None
    if session.get("kid"):
        g.kullanici = db.sorgu("SELECT * FROM kullanicilar WHERE id = ?", (session["kid"],), tek=True)
    if request.endpoint in HERKESE_ACIK:
        return None
    if not g.kullanici:
        return redirect(url_for("giris", sonra=request.path))
    if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
        abort(400, "Form süresi doldu, sayfayı yenileyip tekrar deneyin")
    return None


def rol_gerekli(*roller):
    def dekorator(f):
        @wraps(f)
        def sarici(*a, **kw):
            if g.kullanici["rol"] not in roller:
                flash("Bu işlem için yetkiniz yok.", "danger")
                return redirect(request.referrer or url_for("panel"))
            return f(*a, **kw)
        return sarici
    return dekorator


@app.route("/giris", methods=["GET", "POST"])
def giris():
    if request.method == "POST":
        k = db.sorgu("SELECT * FROM kullanicilar WHERE kullanici_adi = ?", (request.form.get("kullanici_adi", ""),),
                     tek=True)
        if k and check_password_hash(k["sifre_ozet"], request.form.get("sifre", "")):
            session.clear()
            session["kid"] = k["id"]
            db.gunluk("giris", "kullanici", k["id"], None, k["kullanici_adi"])
            sonra = request.args.get("sonra", "")
            return redirect(sonra if sonra.startswith("/") and not sonra.startswith("//") else url_for("panel"))
        flash("Kullanıcı adı veya şifre hatalı.", "danger")
    return render_template("giris.html")


@app.post("/cikis")
def cikis():
    session.clear()
    return redirect(url_for("giris"))


def ku():
    return g.kullanici["kullanici_adi"]


# ============================================================ Panel

@app.route("/")
def panel():
    sayilar = {r["durum"]: (r["adet"], r["toplam"]) for r in db.sorgu(
        "SELECT durum, COUNT(*) adet, SUM(tutar) toplam FROM odeme_talimatlari GROUP BY durum")}
    bugun = date.today().isoformat()
    pos_bugun = db.sorgu(
        """SELECT COUNT(*) adet, COALESCE(SUM(tutar - iade_tutari), 0) toplam FROM pos_islemleri
           WHERE durum IN ('basarili','kismi_iade') AND substr(guncelleme, 1, 10) = ?""", (bugun,), tek=True)
    hesaplar = db.sorgu("""SELECT h.*, b.ad baglanti_ad FROM banka_hesaplari h
                           JOIN banka_baglantilari b ON b.id = h.baglanti_id ORDER BY h.ad""")
    son = db.sorgu("SELECT * FROM odeme_talimatlari ORDER BY id DESC LIMIT 8")
    son_pos = db.sorgu("SELECT * FROM pos_islemleri ORDER BY id DESC LIMIT 8")
    gunluk_cikis = db.sorgu(
        """SELECT substr(olusturma, 1, 10) gun, SUM(tutar) toplam FROM odeme_talimatlari
           WHERE durum = 'basarili' AND olusturma >= date('now', '-13 day') GROUP BY gun ORDER BY gun""")
    return render_template("panel.html", sayilar=sayilar, pos_bugun=pos_bugun, hesaplar=hesaplar, son=son,
                           son_pos=son_pos, gunluk_cikis=gunluk_cikis)


# ============================================================ Ödeme talimatları

@app.route("/talimatlar", methods=["GET", "POST"])
def talimatlar():
    con = db.baglan()
    if request.method == "POST":
        idler = [int(x) for x in request.form.getlist("secili")]
        islem = request.form.get("islem")
        if not idler:
            flash("Önce talimat seçin.", "warning")
        elif islem == "onayla":
            tamam = 0
            for tid in idler:
                try:
                    servis.talimat_onayla(con, tid, ku(), g.kullanici["rol"])
                    tamam += 1
                except ValueError as e:
                    flash(str(e), "warning")
            if tamam:
                flash(f"{tamam} talimat onaylandı.", "success")
        elif islem == "reddet":
            for tid in idler:
                try:
                    servis.talimat_reddet(con, tid, ku(), request.form.get("neden", ""))
                except ValueError as e:
                    flash(str(e), "warning")
            flash("Seçilen talimatlar reddedildi.", "info")
        elif islem == "gonder":
            if g.kullanici["rol"] not in ("onayci", "yonetici"):
                flash("Bankaya gönderme yetkiniz yok.", "danger")
            else:
                gon, hat = servis.talimatlari_gonder(con, idler)
                flash(f"{gon} talimat bankaya iletildi, {hat} talimatta hata oluştu.", "info" if not hat else "warning")
        return redirect(request.full_path)

    sql = """SELECT t.*, h.ad hesap_ad FROM odeme_talimatlari t JOIN banka_hesaplari h ON h.id = t.hesap_id
             WHERE 1=1"""
    p = []
    if request.args.get("durum"):
        sql += " AND t.durum = ?"
        p.append(request.args["durum"])
    if request.args.get("hesap_id"):
        sql += " AND t.hesap_id = ?"
        p.append(request.args["hesap_id"])
    if request.args.get("ara"):
        sql += " AND (t.alici_unvan LIKE ? OR t.referans LIKE ? OR t.aciklama LIKE ? OR t.harici_id LIKE ?)"
        p += [f"%{request.args['ara']}%"] * 4
    if request.args.get("baslangic"):
        sql += " AND t.odeme_tarihi >= ?"
        p.append(request.args["baslangic"])
    if request.args.get("bitis"):
        sql += " AND t.odeme_tarihi <= ?"
        p.append(request.args["bitis"])
    sql += " ORDER BY t.id DESC LIMIT 500"
    liste = db.sorgu(sql, p)
    if request.args.get("bicim") == "csv":
        return csv_yanit(liste)
    return render_template("talimatlar.html", liste=liste, hesaplar=db.sorgu("SELECT * FROM banka_hesaplari"),
                           toplam=sum(t["tutar"] for t in liste))


def csv_yanit(liste):
    """Banka internet şubesinin toplu ödeme ekranına yüklenebilecek, Excel uyumlu dosya."""
    cikti = io.StringIO()
    yaz = csv.writer(cikti, delimiter=";")
    yaz.writerow(["Referans", "Gönderen Hesap", "Alıcı Unvan", "Alıcı IBAN", "Tutar", "Döviz", "Tür",
                  "Ödeme Tarihi", "Açıklama", "Durum", "Banka Referans"])
    for t in liste:
        yaz.writerow([t["referans"], t["hesap_ad"], t["alici_unvan"], t["alici_iban"], para(t["tutar"]), t["doviz"],
                      t["tur"], t["odeme_tarihi"], t["aciklama"] or "", servis.DURUM_ADLARI[t["durum"]][0],
                      t["banka_referans"] or ""])
    return Response("﻿" + cikti.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=odeme_talimatlari_{date.today()}.csv"})


@app.route("/talimatlar/yeni", methods=["GET", "POST"])
def talimat_yeni():
    if request.method == "POST":
        veri = request.form.to_dict()
        tid, hatalar = servis.talimat_olustur(db.baglan(), veri, ku())
        if not hatalar:
            if veri.get("alici_kaydet") and not veri.get("alici_id"):
                db.calistir("INSERT OR IGNORE INTO alicilar(unvan, iban) VALUES (?,?)",
                            (veri["alici_unvan"].strip(), iban_temizle(veri["alici_iban"])))
            flash("Talimat oluşturuldu ve onaya gönderildi.", "success")
            return redirect(url_for("talimat_detay", tid=tid))
        for h in hatalar:
            flash(h, "danger")
    return render_template("talimat_form.html", hesaplar=db.sorgu("SELECT * FROM banka_hesaplari ORDER BY ad"),
                           alicilar=db.sorgu("SELECT * FROM alicilar ORDER BY unvan"),
                           veri=request.form if request.method == "POST" else request.args)


@app.route("/talimatlar/<int:tid>")
def talimat_detay(tid):
    t = db.sorgu("""SELECT t.*, h.ad hesap_ad, h.iban hesap_iban FROM odeme_talimatlari t
                    JOIN banka_hesaplari h ON h.id = t.hesap_id WHERE t.id = ?""", (tid,), tek=True)
    if not t:
        abort(404)
    gecmis = db.sorgu("SELECT * FROM islem_gunlugu WHERE nesne = 'talimat' AND nesne_id = ? ORDER BY id", (tid,))
    hareket = db.sorgu("SELECT * FROM hesap_hareketleri WHERE eslesen_talimat_id = ?", (tid,), tek=True)
    return render_template("talimat_detay.html", t=t, gecmis=gecmis, hareket=hareket)


@app.post("/talimatlar/<int:tid>/<islem>")
def talimat_islem(tid, islem):
    con = db.baglan()
    try:
        if islem == "onayla":
            servis.talimat_onayla(con, tid, ku(), g.kullanici["rol"])
            flash("Talimat onaylandı. Ödeme tarihi geldiğinde bankaya otomatik iletilir.", "success")
        elif islem == "reddet":
            servis.talimat_reddet(con, tid, ku(), request.form.get("neden", ""))
            flash("Talimat reddedildi.", "info")
        elif islem == "gonder":
            if g.kullanici["rol"] not in ("onayci", "yonetici"):
                raise ValueError("Bankaya gönderme yetkiniz yok")
            gon, hat = servis.talimatlari_gonder(con, [tid])
            if not gon and not hat:
                raise ValueError("Talimat onaylı değil ya da ödeme tarihi henüz gelmedi")
            t = db.sorgu("SELECT durum, hata_mesaji FROM odeme_talimatlari WHERE id = ?", (tid,), tek=True)
            flash("Talimat bankaya iletildi." if gon else f"Gönderilemedi: {t['hata_mesaji']}",
                  "success" if gon else "danger")
        elif islem == "sorgula":
            n = servis.durumlari_sorgula(con)
            flash(f"Banka durumu sorgulandı ({n} talimat güncellendi).", "info")
        elif islem == "yeniden":
            t = db.sorgu("SELECT * FROM odeme_talimatlari WHERE id = ?", (tid,), tek=True)
            if t["durum"] != "hatali":
                raise ValueError("Yalnızca hatalı talimatlar yeniden onaya gönderilebilir")
            servis.durum_degistir(con, tid, "onay_bekliyor", ku(), hata_mesaji=None, onaylayan=None,
                                  banka_referans=None, olusturan=ku())
            flash("Talimat yeniden onaya gönderildi.", "info")
        else:
            abort(404)
    except (ValueError, AdaptorHatasi) as e:
        flash(str(e), "danger")
    return redirect(url_for("talimat_detay", tid=tid))


@app.route("/talimatlar/yukle", methods=["GET", "POST"])
def talimat_yukle():
    """CSV / Excel'den kaydedilmiş dosya ile toplu talimat yükleme. Her yükleme bir 'paket' oluşturur."""
    hesaplar = db.sorgu("SELECT * FROM banka_hesaplari ORDER BY ad")
    if request.method == "POST":
        dosya = request.files.get("dosya")
        if not dosya or not dosya.filename:
            flash("Dosya seçin.", "warning")
            return redirect(request.url)
        ham = dosya.read()
        if ham[:2] == b"PK" or ham[:4] == b"\xd0\xcf\x11\xe0":
            # .xlsx (ZIP) ve eski .xls (OLE) ikili dosyalardır, CSV olarak okunamaz.
            flash("Excel dosyası doğrudan yüklenemez; Excel'de 'CSV UTF-8' olarak kaydedip yükleyin.", "danger")
            return redirect(request.url)
        try:
            metin = ham.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                metin = ham.decode("cp1254")  # Excel'in Türkçe Windows varsayılanı
            except UnicodeDecodeError:
                flash("Dosya okunamadı; UTF-8 veya Windows-1254 kodlu bir CSV dosyası seçin.", "danger")
                return redirect(request.url)
        try:
            ayrac = csv.Sniffer().sniff(metin.splitlines()[0], delimiters=";,\t").delimiter
        except (csv.Error, IndexError):
            ayrac = ";"
        satirlar = list(csv.DictReader(io.StringIO(metin), delimiter=ayrac))
        if not satirlar:
            # Boş dosya için içi boş bir ödeme paketi oluşturulmasın.
            flash("Dosyada başlık satırından sonra talimat satırı bulunamadı.", "warning")
            return redirect(request.url)
        con = db.baglan()
        paket_id = db.calistir("INSERT INTO odeme_paketleri(ad, hesap_id, olusturan) VALUES (?,?,?)",
                               (request.form.get("paket_adi") or dosya.filename, request.form.get("hesap_id"), ku()))
        basarili, hatalar = 0, []
        for no, s in enumerate(satirlar, start=2):
            s = {(k or "").strip().lower(): (v or "").strip() for k, v in s.items()}
            s.update(hesap_id=request.form.get("hesap_id"), paket_id=paket_id)
            _, h = servis.talimat_olustur(con, s, ku(), kaynak="csv")
            if h:
                hatalar.append(f"Satır {no}: {', '.join(h)}")
            else:
                basarili += 1
        flash(f"{basarili} talimat yüklendi (paket #{paket_id}).", "success" if basarili else "warning")
        for h in hatalar[:20]:
            flash(h, "danger")
        if len(hatalar) > 20:
            flash(f"... ve {len(hatalar) - 20} hatalı satır daha.", "danger")
        return redirect(url_for("talimatlar", durum="onay_bekliyor"))
    return render_template("talimat_yukle.html", hesaplar=hesaplar)


@app.get("/talimatlar/ornek.csv")
def ornek_csv():
    metin = ("alici_unvan;alici_iban;tutar;aciklama;odeme_tarihi;tur;harici_id\n"
             f"Örnek Tedarikçi A.Ş.;TR..........................;12.500,00;Fatura 2026-145;{date.today()};EFT;ERP-0001\n")
    return Response("﻿" + metin, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=ornek_talimat.csv"})


# ============================================================ Alıcılar

@app.route("/alicilar", methods=["GET", "POST"])
def alicilar():
    if request.method == "POST":
        iban = iban_temizle(request.form.get("iban"))
        if not request.form.get("unvan", "").strip() or not iban_gecerli(iban):
            flash("Unvan zorunlu ve IBAN geçerli olmalı.", "danger")
        elif db.sorgu("SELECT 1 FROM alicilar WHERE iban = ?", (iban,), tek=True):
            flash("Bu IBAN zaten kayıtlı.", "warning")
        else:
            db.calistir("INSERT INTO alicilar(unvan, iban, vkn_tckn, eposta, notlar) VALUES (?,?,?,?,?)",
                        (request.form["unvan"].strip(), iban, request.form.get("vkn_tckn"),
                         request.form.get("eposta"), request.form.get("notlar")))
            flash("Alıcı eklendi.", "success")
        return redirect(url_for("alicilar"))
    liste = db.sorgu("""SELECT a.*, COUNT(t.id) adet, COALESCE(SUM(CASE WHEN t.durum = 'basarili' THEN t.tutar END), 0) odenen
                        FROM alicilar a LEFT JOIN odeme_talimatlari t ON t.alici_id = a.id
                        GROUP BY a.id ORDER BY a.unvan""")
    return render_template("alicilar.html", liste=liste)


@app.post("/alicilar/<int:aid>/sil")
def alici_sil(aid):
    if db.sorgu("SELECT 1 FROM odeme_talimatlari WHERE alici_id = ?", (aid,), tek=True):
        flash("Talimatı olan alıcı silinemez.", "warning")
    else:
        db.calistir("DELETE FROM alicilar WHERE id = ?", (aid,))
        flash("Alıcı silindi.", "info")
    return redirect(url_for("alicilar"))


# ============================================================ Banka hesapları ve hareketler

@app.route("/hesaplar", methods=["GET", "POST"])
def hesaplar():
    if request.method == "POST":
        if g.kullanici["rol"] != "yonetici":
            abort(403)
        iban = iban_temizle(request.form.get("iban"))
        if not iban_gecerli(iban):
            flash("IBAN geçersiz.", "danger")
        else:
            db.calistir("INSERT INTO banka_hesaplari(baglanti_id, ad, iban, doviz) VALUES (?,?,?,?)",
                        (request.form["baglanti_id"], request.form["ad"].strip(), iban,
                         request.form.get("doviz", "TRY")))
            flash("Hesap eklendi.", "success")
        return redirect(url_for("hesaplar"))
    liste = db.sorgu("""SELECT h.*, b.ad baglanti_ad, b.adaptor FROM banka_hesaplari h
                        JOIN banka_baglantilari b ON b.id = h.baglanti_id ORDER BY h.ad""")
    return render_template("hesaplar.html", liste=liste,
                           baglantilar=db.sorgu("SELECT * FROM banka_baglantilari WHERE tur = 'hesap' ORDER BY ad"))


@app.post("/hesaplar/<int:hid>/senkronize")
def hesap_senkronize(hid):
    try:
        yeni, eslesen = servis.hesap_senkronize(db.baglan(), hid)
        flash(f"Bakiye güncellendi. {yeni} yeni hareket alındı, {eslesen} ödeme eşleştirildi.", "success")
    except AdaptorHatasi as e:
        flash(f"Banka ile bağlantı kurulamadı: {e}", "danger")
    return redirect(request.referrer or url_for("hesaplar"))


@app.get("/hesaplar/<int:hid>/hareketler")
def hesap_hareketleri(hid):
    hesap = db.sorgu("SELECT * FROM banka_hesaplari WHERE id = ?", (hid,), tek=True)
    if not hesap:
        abort(404)
    sql, p = """SELECT hh.*, t.referans talimat_ref FROM hesap_hareketleri hh
                LEFT JOIN odeme_talimatlari t ON t.id = hh.eslesen_talimat_id WHERE hh.hesap_id = ?""", [hid]
    if request.args.get("yon") == "giris":
        sql += " AND hh.tutar > 0"
    elif request.args.get("yon") == "cikis":
        sql += " AND hh.tutar < 0"
    if request.args.get("eslesmemis"):
        sql += " AND hh.tutar < 0 AND hh.eslesen_talimat_id IS NULL"
    liste = db.sorgu(sql + " ORDER BY hh.tarih DESC LIMIT 1000", p)
    return render_template("hareketler.html", hesap=hesap, liste=liste)


# ============================================================ Sanal POS (yönetim)

@app.route("/pos", methods=["GET", "POST"])
def pos_listesi():
    if request.method == "POST":
        siparis_no, hatalar = servis.pos_islem_olustur(db.baglan(), request.form.to_dict())
        if hatalar:
            for h in hatalar:
                flash(h, "danger")
        else:
            flash("Ödeme linki oluşturuldu. Linki müşterinize iletin.", "success")
            i = db.sorgu("SELECT id FROM pos_islemleri WHERE siparis_no = ?", (siparis_no,), tek=True)
            return redirect(url_for("pos_detay", pid=i["id"]))
        return redirect(url_for("pos_listesi"))
    sql, p = """SELECT p.*, b.ad baglanti_ad FROM pos_islemleri p
                JOIN banka_baglantilari b ON b.id = p.baglanti_id WHERE 1=1""", []
    if request.args.get("durum"):
        sql += " AND p.durum = ?"
        p.append(request.args["durum"])
    liste = db.sorgu(sql + " ORDER BY p.id DESC LIMIT 500", p)
    return render_template("pos.html", liste=liste, baglantilar=db.sorgu(
        "SELECT * FROM banka_baglantilari WHERE tur = 'pos' AND aktif = 1 ORDER BY ad"))


@app.get("/pos/<int:pid>")
def pos_detay(pid):
    i = db.sorgu("""SELECT p.*, b.ad baglanti_ad FROM pos_islemleri p
                    JOIN banka_baglantilari b ON b.id = p.baglanti_id WHERE p.id = ?""", (pid,), tek=True)
    if not i:
        abort(404)
    gecmis = db.sorgu("SELECT * FROM islem_gunlugu WHERE nesne = 'pos' AND nesne_id = ? ORDER BY id", (pid,))
    return render_template("pos_detay.html", i=i, gecmis=gecmis,
                           link=url_for("odeme_sayfasi", siparis_no=i["siparis_no"], _external=True))


@app.post("/pos/<int:pid>/<islem>")
@rol_gerekli("onayci", "yonetici")
def pos_islem(pid, islem):
    i = db.sorgu("SELECT * FROM pos_islemleri WHERE id = ?", (pid,), tek=True)
    if not i:
        abort(404)
    try:
        if islem == "iade":
            servis.pos_iade(db.baglan(), i, tutar_coz(request.form.get("tutar")), ku())
            flash("İade yapıldı.", "success")
        elif islem == "iptal":
            servis.pos_iptal(db.baglan(), i, ku())
            flash("İşlem iptal edildi.", "success")
        else:
            abort(404)
    except (ValueError, AdaptorHatasi) as e:
        flash(str(e), "danger")
    return redirect(url_for("pos_detay", pid=pid))


# ============================================================ Müşteri ödeme sayfası ve 3D dönüşü

def _islem(siparis_no):
    i = db.sorgu("SELECT * FROM pos_islemleri WHERE siparis_no = ?", (siparis_no,), tek=True)
    if not i:
        abort(404)
    return i


def _donus_url(siparis_no):
    return AYAR["dis_adres"].rstrip("/") + url_for("odeme_donus", siparis_no=siparis_no)


@app.route("/odeme/<siparis_no>", methods=["GET", "POST"])
def odeme_sayfasi(siparis_no):
    i = _islem(siparis_no)
    if i["durum"] != "baslatildi":
        return redirect(url_for("odeme_sonuc", siparis_no=siparis_no))
    baglanti = db.sorgu("SELECT * FROM banka_baglantilari WHERE id = ?", (i["baglanti_id"],), tek=True)
    adaptor = pos_adaptoru(baglanti)

    if adaptor.MOD == "sunucu":
        if request.method == "POST":
            kart = {"no": request.form.get("kart_no", "").replace(" ", ""), "ay": request.form.get("ay", ""),
                    "yil": request.form.get("yil", ""), "cvv": request.form.get("cvv", ""),
                    "ad": request.form.get("kart_sahibi", ""), "ip": request.remote_addr}
            try:
                return adaptor.uc_d_baslat(dict(i), kart, _donus_url(siparis_no))
            except AdaptorHatasi as e:
                flash(str(e), "danger")
        return render_template("odeme_sayfasi.html", i=i, eylem=url_for("odeme_sayfasi", siparis_no=siparis_no),
                               gizli={}, alanlar={"no": "kart_no", "ay": "ay", "yil": "yil", "cvv": "cvv",
                                                  "ad": "kart_sahibi"})
    try:
        eylem, gizli = adaptor.odeme_formu(dict(i), _donus_url(siparis_no))
    except AdaptorHatasi as e:
        return render_template("odeme_sonuc.html", i=i, hata=str(e))
    return render_template("odeme_sayfasi.html", i=i, eylem=eylem, gizli=gizli, alanlar=adaptor.KART_ALANLARI)


@app.route("/odeme/<siparis_no>/donus", methods=["GET", "POST"])
def odeme_donus(siparis_no):
    i = _islem(siparis_no)
    form = request.form.to_dict() if request.method == "POST" else request.args.to_dict()
    servis.pos_donus_isle(db.baglan(), i, form)
    return redirect(url_for("odeme_sonuc", siparis_no=siparis_no))


@app.get("/odeme/<siparis_no>/sonuc")
def odeme_sonuc(siparis_no):
    return render_template("odeme_sonuc.html", i=_islem(siparis_no), hata=None)


@app.post("/sim3d")
def sim3d():
    try:
        return render_template("sim3d.html", s=sim3d_karsila(request.form.to_dict()))
    except ValueError as e:
        abort(400, str(e))


@app.post("/sim3d/onay")
def sim3d_onay():
    try:
        alanlar = sim3d_sonuc_alanlari(request.form.to_dict(), request.form.get("karar") == "onay")
    except ValueError as e:
        abort(400, str(e))
    return render_template("yonlendir.html", eylem=request.form["donus_url"], alanlar=alanlar)


# ============================================================ Banka bağlantıları (yönetici)

@app.get("/baglantilar")
@rol_gerekli("yonetici")
def baglantilar():
    return render_template("baglantilar.html", liste=db.sorgu("SELECT * FROM banka_baglantilari ORDER BY tur, ad"),
                           adaptorler=adaptor_listesi())


@app.route("/baglantilar/yeni", methods=["GET", "POST"], defaults={"bid": None})
@app.route("/baglantilar/<int:bid>", methods=["GET", "POST"])
@rol_gerekli("yonetici")
def baglanti_form(bid):
    kayit = db.sorgu("SELECT * FROM banka_baglantilari WHERE id = ?", (bid,), tek=True) if bid else None
    sablonlar = {f"{tur}:{anahtar}": {k: ornek for k, _, ornek in alanlar}
                 for tur, anahtar, _, alanlar in adaptor_listesi()}
    if request.method == "POST":
        try:
            ayarlar = json.loads(request.form.get("ayarlar") or "{}")
            if not isinstance(ayarlar, dict):
                raise ValueError("Ayarlar bir JSON nesnesi olmalı")
        except ValueError as e:
            flash(f"Ayarlar geçerli JSON değil: {e}", "danger")
            return render_template("baglanti_form.html", kayit=request.form, adaptorler=adaptor_listesi(), sablonlar=sablonlar)
        tur, adaptor = request.form["adaptor"].split(":", 1)
        degerler = (request.form["ad"].strip(), adaptor, tur, json.dumps(ayarlar, ensure_ascii=False, indent=2),
                    1 if request.form.get("aktif") else 0)
        if kayit:
            db.calistir("UPDATE banka_baglantilari SET ad=?, adaptor=?, tur=?, ayarlar=?, aktif=? WHERE id=?",
                        (*degerler, bid))
        else:
            bid = db.calistir("INSERT INTO banka_baglantilari(ad, adaptor, tur, ayarlar, aktif) VALUES (?,?,?,?,?)",
                              degerler)
        db.gunluk("baglanti_kaydedildi", "baglanti", bid, f"{tur}:{adaptor}", ku())
        flash("Bağlantı kaydedildi.", "success")
        return redirect(url_for("baglantilar"))
    return render_template("baglanti_form.html", kayit=kayit, adaptorler=adaptor_listesi(), sablonlar=sablonlar)


# ============================================================ Yönetim: kullanıcılar, API anahtarları, webhooklar

@app.route("/yonetim", methods=["GET", "POST"])
@rol_gerekli("yonetici")
def yonetim():
    if request.method == "POST":
        islem = request.form.get("islem")
        if islem == "kullanici_ekle":
            ad, sifre = request.form.get("kullanici_adi", "").strip(), request.form.get("sifre", "")
            if not ad or len(sifre) < 8:
                flash("Kullanıcı adı zorunlu, şifre en az 8 karakter olmalı.", "danger")
            elif db.sorgu("SELECT 1 FROM kullanicilar WHERE kullanici_adi = ?", (ad,), tek=True):
                flash("Bu kullanıcı adı alınmış.", "warning")
            else:
                db.calistir("INSERT INTO kullanicilar(kullanici_adi, sifre_ozet, rol) VALUES (?,?,?)",
                            (ad, generate_password_hash(sifre), request.form.get("rol", "hazirlayici")))
                flash("Kullanıcı eklendi.", "success")
        elif islem == "kullanici_sil":
            if int(request.form["id"]) == g.kullanici["id"]:
                flash("Kendinizi silemezsiniz.", "warning")
            else:
                db.calistir("DELETE FROM kullanicilar WHERE id = ?", (request.form["id"],))
                flash("Kullanıcı silindi.", "info")
        elif islem == "anahtar_olustur":
            anahtar = "bom_" + secrets.token_urlsafe(32)
            db.calistir("INSERT INTO api_anahtarlari(ad, on_ek, anahtar_ozet) VALUES (?,?,?)",
                        (request.form.get("ad") or "ERP", anahtar[:10], anahtar_ozet(anahtar)))
            flash(f"Yeni API anahtarı (yalnızca bir kez gösterilir, şimdi kopyalayın): {anahtar}", "warning")
        elif islem == "anahtar_iptal":
            db.calistir("UPDATE api_anahtarlari SET aktif = 0 WHERE id = ?", (request.form["id"],))
            flash("API anahtarı iptal edildi.", "info")
        elif islem == "webhook_ekle":
            url = request.form.get("url", "").strip()
            if not url.startswith(("http://", "https://")):
                flash("Webhook adresi http(s):// ile başlamalı.", "danger")
            else:
                anahtar = secrets.token_hex(24)
                db.calistir("INSERT INTO webhooklar(url, gizli_anahtar, olaylar) VALUES (?,?,?)",
                            (url, anahtar, request.form.get("olaylar") or "*"))
                flash(f"Webhook eklendi. İmza anahtarı (alıcı tarafta X-Imza doğrulaması için): {anahtar}", "warning")
        elif islem == "webhook_sil":
            db.calistir("DELETE FROM webhooklar WHERE id = ?", (request.form["id"],))
            flash("Webhook silindi.", "info")
        db.gunluk(f"yonetim_{islem}", None, None, None, ku())
        return redirect(url_for("yonetim"))
    return render_template("yonetim.html",
                           kullanicilar=db.sorgu("SELECT * FROM kullanicilar ORDER BY kullanici_adi"),
                           anahtarlar=db.sorgu("SELECT * FROM api_anahtarlari ORDER BY id DESC"),
                           webhooklar=db.sorgu("SELECT * FROM webhooklar ORDER BY id"))


@app.route("/sifre", methods=["GET", "POST"])
def sifre_degistir():
    if request.method == "POST":
        if not check_password_hash(g.kullanici["sifre_ozet"], request.form.get("eski", "")):
            flash("Mevcut şifre hatalı.", "danger")
        elif len(request.form.get("yeni", "")) < 8 or request.form["yeni"] != request.form.get("yeni2"):
            flash("Yeni şifre en az 8 karakter olmalı ve iki alan aynı olmalı.", "danger")
        else:
            db.calistir("UPDATE kullanicilar SET sifre_ozet = ? WHERE id = ?",
                        (generate_password_hash(request.form["yeni"]), g.kullanici["id"]))
            flash("Şifreniz değiştirildi.", "success")
            return redirect(url_for("panel"))
    return render_template("sifre.html")


@app.get("/gunluk")
def gunluk():
    return render_template("gunluk.html", liste=db.sorgu("SELECT * FROM islem_gunlugu ORDER BY id DESC LIMIT 500"))


@app.get("/api-dokumani")
def api_dokumani():
    return render_template("api_dokumani.html", taban=request.host_url.rstrip("/") + "/api/v1",
                           pos_adaptorleri=POS_ADAPTORLERI)


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
def hata_sayfasi(e):
    return render_template("hata.html", hata=e), e.code


db.hazirla()

if __name__ == "__main__":
    servis.zamanlayici_baslat()
    app.run(host="127.0.0.1", port=5000, debug=False)
