"""ayarlar.py için birim testleri. Çalıştırma: python -m unittest"""
import json
import os
import tempfile
import unittest
from unittest import mock

import ayarlar


class GizliAnahtarTestleri(unittest.TestCase):
    def test_ornek_dosyadaki_gizli_anahtar_kullanilmaz(self):
        # README'deki gibi config.ornek.json düzenlenmeden config.json olarak kopyalanmış durum
        ornek_yol = os.path.join(ayarlar.KOK, "config.ornek.json")
        with mock.patch.object(ayarlar, "_YOL", ornek_yol), self.assertLogs("ayarlar", level="WARNING"):
            ayar = ayarlar.yukle()
        self.assertNotEqual(ayar["gizli_anahtar"], ayarlar.ORNEK_GIZLI_ANAHTAR)
        self.assertEqual(len(ayar["gizli_anahtar"]), 64)

    def test_kullanicinin_gizli_anahtari_korunur(self):
        with tempfile.TemporaryDirectory() as klasor:
            yol = os.path.join(klasor, "config.json")
            with open(yol, "w", encoding="utf-8") as f:
                json.dump({"gizli_anahtar": "test-icin-ozel-deger"}, f)
            with mock.patch.object(ayarlar, "_YOL", yol):
                self.assertEqual(ayarlar.yukle()["gizli_anahtar"], "test-icin-ozel-deger")


if __name__ == "__main__":
    unittest.main()
