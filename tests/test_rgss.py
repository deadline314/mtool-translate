import json
import os
import shutil
import struct
import tempfile
import unittest
import zlib

import games
from games import rgss
from translator import read_json, write_json_atomic


def make_archive(path, files, base=0x1234):
    """最小的 RGSSAD v3 封包：files = {名稱: 內容}。"""
    key = (base * 9 + 3) & 0xffffffff
    names = [n.encode("utf-8") for n in files]
    start = 12 + sum(16 + len(n) for n in names) + 16
    index, body, off = b"", b"", start
    for (name, data), raw in zip(files.items(), names):
        fk = 0xABCD0000 + len(body)
        index += struct.pack("<4I", off ^ key, len(data) ^ key, fk ^ key, len(raw) ^ key)
        index += bytes(b ^ (key >> 8 * (i % 4)) & 0xff for i, b in enumerate(raw))
        body += rgss._xor(data, fk)
        off += len(data)
    with open(path, "wb") as f:
        f.write(b"RGSSAD\x00\x03" + struct.pack("<I", base) + index + struct.pack("<4I", key, key, key, key) + body)


SCRIPTS = [[1, b"", zlib.compress(b"")],
           [2, rgss.Utf8("ベース".encode("utf-8")), zlib.compress(b'module Vocab\n  Attack = "%s\xe3\x81\xae\xe6\x94\xbb\xe6\x92\x83"\nend\n')],
           [3, b"Main", zlib.compress(b"rgss_main { SceneManager.run }")]]


class MarshalTest(unittest.TestCase):
    def test_round_trip_keeps_bytes_identical(self):
        data = rgss.dump(SCRIPTS)
        self.assertEqual(rgss.dump(rgss.load(data)), data)

    def test_big_and_negative_ints(self):
        for n in (0, 1, 122, 123, 255, 256, 99999999, -1, -123, -124, -256, -70000):
            self.assertEqual(rgss.load(rgss.dump([n])), [n])


class RgssInstallTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        with open(os.path.join(self.d, "Game.ini"), "w") as f:
            f.write("[Game]\nScripts=Data\\Scripts.rvdata2\n")
        with open(os.path.join(self.d, "Game.exe"), "wb") as f:
            f.write(b"MZ")
        self.archive = os.path.join(self.d, "Game.rgss3a")
        self.map = rgss.dump([None, "地図のせりふ\nもう一行"])
        make_archive(self.archive, {"Data\\Map001.rvdata2": self.map, "Data\\Scripts.rvdata2": rgss.dump(SCRIPTS)})
        with open(self.archive, "rb") as f:
            self.original = f.read()
        with open(os.path.join(self.d, "list.json"), "w", encoding="utf-8") as f:
            json.dump({"こんにちは\nさようなら": "こんにちは\nさようなら"}, f, ensure_ascii=False)
        self.game = games.find_game(os.path.join(self.d, "Game.exe"))

    @staticmethod
    def translate(lines, out, say, glossary=None):
        done = read_json(out) if os.path.exists(out) else {}
        done.update({line: "譯" + line for line in lines})
        write_json_atomic(out, done)
        return {}

    def test_install_patches_scripts_and_uninstall_restores_archive(self):
        self.assertEqual(self.game.adapter.id, "rgss3")
        self.assertFalse(self.game.adapter.is_installed(self.game))
        self.game.adapter.install(self.game, log=lambda m: None, translate=self.translate)
        self.assertTrue(self.game.adapter.is_installed(self.game))
        scripts = rgss.load(rgss.read_entry(self.archive))
        self.assertEqual([s[0] for s in scripts], [1, 2, rgss.SCRIPT_ID, 3])      # 插在 Main 前面
        code = zlib.decompress(scripts[2][2]).decode("utf-8")
        self.assertTrue(code.startswith('MTT_DATA = "'))
        self.assertEqual(rgss.read_entry(self.archive, "Data\\Map001.rvdata2"), self.map)
        # 重裝不會疊兩份
        self.game.adapter.install(self.game, log=lambda m: None, translate=self.translate)
        self.assertEqual(sum(s[0] == rgss.SCRIPT_ID for s in rgss.load(rgss.read_entry(self.archive))), 1)
        self.game.adapter.uninstall(self.game, log=lambda m: None)
        with open(self.archive, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_vocab_strings_are_translated_too(self):
        seen = []
        self.game.adapter.install(self.game, log=lambda m: None,
                                  translate=lambda lines, out, say, glossary=None: seen.extend(lines) or self.translate(lines, out, say))
        self.assertIn("%sの攻撃", seen)
        self.assertIn("さようなら", seen)
        self.assertIn("もう一行", seen)          # 直接從封包裡的資料檔讀到的


if __name__ == "__main__":
    unittest.main()
