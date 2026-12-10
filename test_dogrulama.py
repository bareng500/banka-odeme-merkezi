"""dogrulama.py için birim testleri. Çalıştırma: python -m unittest

Testlerde gerçek IBAN veya kart numarası kullanılmaz; IBAN'lar iban_uret() ile üretilir.
"""
import unittest

from dogrulama import iban_bicimle, iban_gecerli, iban_uret, kart_maskele, luhn_gecerli, tutar_coz


class IbanTestleri(unittest.TestCase):
    def test_uretilen_iban_gecerli(self):
        for _ in range(20):
            iban = iban_uret()
            self.assertEqual(len(iban), 26)
            self.assertTrue(iban_gecerli(iban), iban)

    def test_bosluklu_ve_kucuk_harfli_iban_kabul_edilir(self):
        self.assertTrue(iban_gecerli(iban_bicimle(iban_uret()).lower()))

    def test_tek_hane_degisirse_gecersiz(self):
        iban = iban_uret()
        son = "1" if iban[-1] != "1" else "2"
        self.assertFalse(iban_gecerli(iban[:-1] + son))

    def test_eksik_veya_bos_iban_gecersiz(self):
        self.assertFalse(iban_gecerli(iban_uret()[:-1]))
        self.assertFalse(iban_gecerli(""))
        self.assertFalse(iban_gecerli(None))


class KartTestleri(unittest.TestCase):
    def test_luhn(self):
        self.assertTrue(luhn_gecerli("0000 0000 0000 0000"))
        self.assertFalse(luhn_gecerli("0000 0000 0000 0001"))
        self.assertFalse(luhn_gecerli("0000"))  # 12 haneden kısa

    def test_kart_maskele(self):
        self.assertEqual(kart_maskele("0000-0000-0000-1234"), "000000******1234")
        self.assertEqual(kart_maskele("123"), "")


class TutarTestleri(unittest.TestCase):
    def test_turkce_ve_noktali_bicim(self):
        self.assertEqual(tutar_coz("1.234,56"), 1234.56)
        self.assertEqual(tutar_coz("1234.56"), 1234.56)
        self.assertEqual(tutar_coz(" 12 500 "), 12500.0)
        self.assertEqual(tutar_coz(99.999), 100.0)

    def test_gecersiz_tutar_hata_verir(self):
        for deger in ("", "abc", "nan", "inf", "-Infinity", "1e400", float("nan"), float("inf")):
            with self.subTest(deger=deger):
                with self.assertRaises(ValueError):
                    tutar_coz(deger)


if __name__ == "__main__":
    unittest.main()
