"""SQLite veritabanı katmanı."""
import os
import sqlite3

from flask import g
from werkzeug.security import generate_password_hash

from ayarlar import AYAR, KOK
from dogrulama import iban_uret

DB_YOLU = AYAR["veritabani"] if os.path.isabs(AYAR["veritabani"]) else os.path.join(KOK, AYAR["veritabani"])

SEMA = """
CREATE TABLE IF NOT EXISTS banka_baglantilari (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad TEXT NOT NULL,
    adaptor TEXT NOT NULL,              -- simulasyon | banksoft | nestpay | iyzico
    tur TEXT NOT NULL DEFAULT 'hesap',  -- hesap (EFT/havale) | pos (sanal POS)
    ayarlar TEXT NOT NULL DEFAULT '{}', -- JSON: anahtarlar, uç noktalar
    aktif INTEGER NOT NULL DEFAULT 1,
    olusturma TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS banka_hesaplari (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    baglanti_id INTEGER NOT NULL REFERENCES banka_baglantilari(id),
    ad TEXT NOT NULL,
    iban TEXT NOT NULL UNIQUE,
    doviz TEXT NOT NULL DEFAULT 'TRY',
    bakiye REAL NOT NULL DEFAULT 0,
    bakiye_zamani TEXT
);

CREATE TABLE IF NOT EXISTS alicilar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    unvan TEXT NOT NULL,
    iban TEXT NOT NULL UNIQUE,
    vkn_tckn TEXT,
    eposta TEXT,
    notlar TEXT
);

CREATE TABLE IF NOT EXISTS odeme_paketleri (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad TEXT NOT NULL,
    hesap_id INTEGER NOT NULL REFERENCES banka_hesaplari(id),
    olusturan TEXT,
    olusturma TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS odeme_talimatlari (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    referans TEXT NOT NULL UNIQUE,
    paket_id INTEGER REFERENCES odeme_paketleri(id),
    hesap_id INTEGER NOT NULL REFERENCES banka_hesaplari(id),
    alici_id INTEGER REFERENCES alicilar(id),
    alici_unvan TEXT NOT NULL,
    alici_iban TEXT NOT NULL,
    tutar REAL NOT NULL CHECK (tutar > 0),
    doviz TEXT NOT NULL DEFAULT 'TRY',
    aciklama TEXT,
    odeme_tarihi TEXT NOT NULL,
    tur TEXT NOT NULL DEFAULT 'EFT',     -- EFT | HAVALE | FAST
    durum TEXT NOT NULL DEFAULT 'onay_bekliyor',
    -- onay_bekliyor -> onaylandi -> gonderildi -> basarili | hatali ; ayrıca reddedildi / iptal
    banka_referans TEXT,
    hata_mesaji TEXT,
    kaynak TEXT NOT NULL DEFAULT 'web',  -- web | api | csv
    harici_id TEXT,                      -- ERP tarafındaki belge numarası
    olusturan TEXT,
    onaylayan TEXT,
    olusturma TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    guncelleme TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS ix_talimat_durum ON odeme_talimatlari(durum);

CREATE TABLE IF NOT EXISTS pos_islemleri (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    siparis_no TEXT NOT NULL UNIQUE,
    baglanti_id INTEGER NOT NULL REFERENCES banka_baglantilari(id),
    tutar REAL NOT NULL CHECK (tutar > 0),
    doviz TEXT NOT NULL DEFAULT 'TRY',
    taksit INTEGER NOT NULL DEFAULT 1,
    musteri_ad TEXT,
    musteri_eposta TEXT,
    aciklama TEXT,
    kart_maske TEXT,                     -- yalnızca maskeli kart no saklanır
    durum TEXT NOT NULL DEFAULT 'baslatildi',
    -- baslatildi | basarili | basarisiz | iade | kismi_iade | iptal
    iade_tutari REAL NOT NULL DEFAULT 0,
    banka_referans TEXT,
    yetki_kodu TEXT,
    hata_mesaji TEXT,
    harici_id TEXT,
    donus_url TEXT,
    ek_veri TEXT NOT NULL DEFAULT '{}', -- adaptöre özel alanlar (ör. iyzico paymentTransactionId)
    olusturma TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    guncelleme TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS hesap_hareketleri (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hesap_id INTEGER NOT NULL REFERENCES banka_hesaplari(id),
    banka_hareket_id TEXT NOT NULL,
    tarih TEXT NOT NULL,
    tutar REAL NOT NULL,                 -- + giriş, - çıkış
    bakiye REAL,
    aciklama TEXT,
    karsi_iban TEXT,
    karsi_unvan TEXT,
    eslesen_talimat_id INTEGER REFERENCES odeme_talimatlari(id),
    UNIQUE(hesap_id, banka_hareket_id)
);

CREATE TABLE IF NOT EXISTS kullanicilar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kullanici_adi TEXT NOT NULL UNIQUE,
    sifre_ozet TEXT NOT NULL,
    rol TEXT NOT NULL DEFAULT 'hazirlayici' -- yonetici | onayci | hazirlayici
);

CREATE TABLE IF NOT EXISTS api_anahtarlari (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad TEXT NOT NULL,
    on_ek TEXT NOT NULL,
    anahtar_ozet TEXT NOT NULL UNIQUE,
    aktif INTEGER NOT NULL DEFAULT 1,
    olusturma TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS webhooklar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    gizli_anahtar TEXT NOT NULL,
    olaylar TEXT NOT NULL DEFAULT '*',
    aktif INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS islem_gunlugu (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zaman TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    kullanici TEXT,
    olay TEXT NOT NULL,
    nesne TEXT,
    nesne_id INTEGER,
    detay TEXT
);
"""


def ham_baglanti():
    """Flask isteği dışında (zamanlayıcı iş parçacığı) kullanılacak bağlantı."""
    con = sqlite3.connect(DB_YOLU, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def baglan():
    if "db" not in g:
        g.db = ham_baglanti()
    return g.db


def kapat(_hata=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def hazirla():
    """Şemayı oluşturur; ilk kurulumda yönetici kullanıcı ve simülasyon bankası ekler."""
    con = sqlite3.connect(DB_YOLU)
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SEMA)
    if con.execute("SELECT COUNT(*) FROM kullanicilar").fetchone()[0] == 0:
        con.execute(
            "INSERT INTO kullanicilar(kullanici_adi, sifre_ozet, rol) VALUES (?,?,?)",
            ("admin", generate_password_hash(AYAR["ilk_yonetici_sifresi"]), "yonetici"),
        )
    if con.execute("SELECT COUNT(*) FROM banka_baglantilari").fetchone()[0] == 0:
        cur = con.execute(
            "INSERT INTO banka_baglantilari(ad, adaptor, tur, ayarlar) VALUES (?,?,?,?)",
            ("Simülasyon Bankası", "simulasyon", "hesap", '{"basari_orani": 0.9}'),
        )
        con.execute(
            "INSERT INTO banka_hesaplari(baglanti_id, ad, iban, bakiye) VALUES (?,?,?,?)",
            (cur.lastrowid, "Simülasyon Vadesiz TL", iban_uret(), 250000),
        )
        con.execute(
            "INSERT INTO banka_baglantilari(ad, adaptor, tur, ayarlar) VALUES (?,?,?,?)",
            ("Simülasyon Sanal POS", "simulasyon", "pos", "{}"),
        )
    con.commit()
    con.close()


def sorgu(sql, parametreler=(), tek=False):
    satirlar = baglan().execute(sql, parametreler).fetchall()
    return (satirlar[0] if satirlar else None) if tek else satirlar


def calistir(sql, parametreler=()):
    db = baglan()
    cur = db.execute(sql, parametreler)
    db.commit()
    return cur.lastrowid


def gunluk(olay, nesne=None, nesne_id=None, detay=None, kullanici=None, con=None):
    hedef = con or baglan()
    hedef.execute(
        "INSERT INTO islem_gunlugu(kullanici, olay, nesne, nesne_id, detay) VALUES (?,?,?,?,?)",
        (kullanici, olay, nesne, nesne_id, detay),
    )
    hedef.commit()
