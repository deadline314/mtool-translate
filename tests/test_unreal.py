import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from unittest import mock

import games
from games import unreal
from translator import read_json, write_json_atomic

KEY_A, KEY_B, KEY_C = "0" * 31 + "A", "0" * 31 + "B", "0" * 31 + "C"
BLOCK = 0x10000


def ftext(key, text, empty=b"\1\0\0\0\0"):
    return b"\2\0\0\0\0" + empty + struct.pack("<i", 33) + key.encode() + b"\0" + unreal._pack(text)


def code_text(key, text):
    return b"\x29\x01\x34" + text.encode("utf-16le") + b"\0\0\x1f" + key.encode() + b"\0\x1f\0"


def make_container(path, packages, flags=1, version=8):
    """每個套件一個區塊；packages：[(資料, 壓縮方式)]"""
    ids, spans, blocks, data = b"", b"", b"", b""
    for i, (raw, method) in enumerate(packages):
        packed = {"": raw, "Zlib": zlib.compress(raw), "Oodle": b"\xcc\x06" + raw}[method]   # CC 06：Oodle 的「沒壓縮」區塊
        ids += struct.pack("<Q", i) + b"\0\0\0\1"
        spans += (i * BLOCK).to_bytes(5, "big") + len(raw).to_bytes(5, "big")
        blocks += len(data).to_bytes(5, "little") + len(packed).to_bytes(3, "little") + len(raw).to_bytes(3, "little") \
            + bytes([["", "Zlib", "Oodle"].index(method)])
        data += packed
    n = len(packages)
    head = bytearray(144)
    head[:17] = unreal.TOC_MAGIC + bytes([version])
    struct.pack_into("<9I", head, 20, 144, n, n, 12, 2, 32, BLOCK, 0, 1)
    head[80] = flags
    struct.pack_into("<IQI", head, 84, 1, 2 ** 64 - 1, 0)
    with open(path + ".utoc", "wb") as f:
        f.write(bytes(head) + ids + spans + b"\0" * 4 + blocks + b"Zlib".ljust(32, b"\0") + b"Oodle".ljust(32, b"\0"))
    with open(path + ".ucas", "wb") as f:
        f.write(data)


def read_locres(path):
    """照引擎的讀法：{編號: (原文雜湊, 譯文)}"""
    with open(path, "rb") as f:
        b = f.read()
    assert b[:17] == unreal.LOCRES_MAGIC + b"\1"
    at, = struct.unpack_from("<q", b, 17)
    count, = struct.unpack_from("<i", b, at)
    at, texts = at + 4, []
    for _ in range(count):
        text, at = unreal._fstring(b, at)
        texts.append(text)
    assert at == len(b)
    spaces, = struct.unpack_from("<I", b, 25)
    _, at = unreal._fstring(b, 29)
    keys, = struct.unpack_from("<I", b, at)
    at, out = at + 4, {}
    assert spaces == 1
    for _ in range(keys):
        key, at = unreal._fstring(b, at)
        crc, i = struct.unpack_from("<Ii", b, at)
        at += 8
        out[key] = (crc, texts[i])
    return out


class UnrealTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.paks = os.path.join(self.d, "Proj", "Content", "Paks")
        os.makedirs(self.paks)
        self.exe = os.path.join(self.d, "Proj", "Binaries", "Win64", "Proj-Win64-Shipping.exe")
        self.pack([(ftext(KEY_A, "こんにちは"), "Oodle"), (ftext(KEY_B, "一行目です\n 二行目です", b"\0\0\0\0"), "Zlib"),
                   (code_text(KEY_C, "設定する") + ftext("0" * 32, "Start"), "")])

    def pack(self, packages, **kw):
        make_container(os.path.join(self.paks, "Proj-Windows"), packages, **kw)
        self.game = games.find_game(self.exe)

    @staticmethod
    def translate(lines, out, say, glossary=None):
        done = read_json(out) if os.path.exists(out) else {}
        done.update({line: "譯" + line for line in lines})
        write_json_atomic(out, done)
        return {}

    def install(self, translate=None):
        return self.game.adapter.install(self.game, log=lambda m: None, translate=translate or self.translate)

    def test_install_writes_language_files_and_uninstall_removes_them(self):
        self.assertEqual((self.game.adapter.id, self.game.root), ("unreal-iostore", self.d))
        before = sorted(os.listdir(self.paks))
        self.assertIn("4 / 4", self.install())
        self.assertTrue(self.game.adapter.is_installed(self.game))
        loc = os.path.join(self.d, "Proj", "Content", "Localization", "Game")
        for culture in unreal.CULTURES:
            got = read_locres(os.path.join(loc, culture, "Game.locres"))
            self.assertEqual({k: t for k, (_, t) in got.items()},
                             {KEY_A: "譯こんにちは", KEY_B: "譯一行目です\n 譯二行目です", KEY_C: "譯設定する"})
            self.assertEqual(got[KEY_A][0], zlib.crc32("こんにちは".encode("utf-32le")))
        self.assertEqual(sorted(os.listdir(self.paks)), before)
        self.game.adapter.uninstall(self.game)
        self.assertFalse(self.game.adapter.is_installed(self.game))
        self.assertFalse(os.path.exists(os.path.dirname(loc)))

    def test_nothing_is_written_when_translation_stops(self):
        with self.assertRaises(games.InstallError):
            self.install(lambda *a, **k: {"stopped": True})
        self.assertFalse(os.path.exists(os.path.join(self.d, "Proj", "Content", "Localization")))

    def test_refuses_encrypted_damaged_and_already_localized_games(self):
        self.pack([(ftext(KEY_A, "こんにちは"), "")], flags=3)
        with self.assertRaisesRegex(games.InstallError, "加密"):
            self.install()
        self.pack([(ftext(KEY_A, "こんにちは"), "Oodle")])
        with mock.patch.object(unreal.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"")), \
                self.assertRaisesRegex(games.InstallError, "Oodle"):
            self.install()
        for folder, message in ((b"zh-Hans/", "內建中文"), (b"en/", "多國語言")):
            index = b"../../../Proj/Content/Localization/Game/" + folder
            with open(os.path.join(self.paks, "Proj-Windows.pak"), "wb") as f:
                f.write(b"data" + index + bytes(17) + unreal.PAK_MAGIC + struct.pack("<IQQ", 11, 4, len(index)) + bytes(180))
            self.game = games.find_game(self.exe)
            with self.assertRaisesRegex(games.InstallError, message):
                self.install()

    def test_foreign_language_files_are_not_touched(self):
        meta = os.path.join(self.game.info["loc"], "Game.locmeta")
        os.makedirs(os.path.dirname(meta))
        with open(meta, "wb") as f:
            f.write(b"other")
        self.assertFalse(self.game.adapter.can_uninstall(self.game))
        with self.assertRaises(games.InstallError):
            self.install()

    def test_live2d_parameter_names_are_skipped_and_first_text_wins_a_shared_key(self):
        self.pack([(b"Model_cdi3\0" + ftext(KEY_A, "まぶた"), ""), (ftext(KEY_B, "ひとつめ"), ""), (ftext(KEY_B, "ふたつめ"), "")])
        logs = []
        self.assertEqual(self.game.adapter._extract(self.game, logs.append), {KEY_B: "ひとつめ"})
        self.assertIn("1 處", logs[0])


if __name__ == "__main__":
    unittest.main()
