import os
import shutil
import struct
import tempfile
import unittest
from unittest import mock

import games
from games import godot
from translator import read_json, write_json_atomic


class GodotTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        with open(os.path.join(self.d, "Game.exe"), "wb") as f:
            f.write(b"MZ")
        with open(os.path.join(self.d, "Game.pck"), "wb") as f:
            f.write(b"GDPC" + struct.pack("<4I", 2, 4, 3, 0))
        self.game = games.find_game(os.path.join(self.d, "Game.exe"))

    @staticmethod
    def translate(lines, out, say, glossary=None):
        done = read_json(out) if os.path.exists(out) else {}
        done.update({line: "譯" + line for line in lines})
        write_json_atomic(out, done)
        return {}

    def test_godot3_pack_is_not_claimed(self):
        with open(os.path.join(self.d, "Game.pck"), "wb") as f:
            f.write(b"GDPC" + struct.pack("<4I", 1, 3, 5, 0))
        self.assertNotEqual(games.find_game(os.path.join(self.d, "Game.exe")).adapter.id, "godot4")

    def test_pack_inside_exe(self):
        exe = os.path.join(self.d, "Game.exe")
        os.remove(os.path.join(self.d, "Game.pck"))
        for major, size_off, claimed in ((4, 0, True), (3, 0, False), (4, 9999, False)):
            pack = b"GDPC" + struct.pack("<4I", 2, major, 3, 0)
            with open(exe, "wb") as f:
                f.write(b"MZ" + bytes(50) + pack + struct.pack("<Q", len(pack) + size_off) + b"GDPC")
            self.assertEqual(games.find_game(exe).adapter.id == "godot4", claimed, (major, size_off))

    def test_install_writes_override_and_uninstall_restores_users_file(self):
        self.assertEqual(self.game.adapter.id, "godot4")
        with open(os.path.join(self.d, "override.cfg"), "w") as f:
            f.write("[display]\n")
        with mock.patch.object(godot.GodotAdapter, "_dump", return_value=["こんにちは\nさようなら", "abc"]):
            msg = self.game.adapter.install(self.game, log=lambda m: None, translate=self.translate)
        self.assertIn("3 / 3", msg)          # 整句 + 兩行
        self.assertTrue(self.game.adapter.is_installed(self.game))
        with open(os.path.join(self.d, "override.cfg"), encoding="utf-8") as f:
            self.assertIn(os.path.join(self.d, "mtt_godot.gd").replace("\\", "/"), f.read())
        self.game.adapter.uninstall(self.game, log=lambda m: None)
        with open(os.path.join(self.d, "override.cfg")) as f:
            self.assertEqual(f.read(), "[display]\n")
        self.assertFalse(os.path.exists(os.path.join(self.d, "mtt_godot.gd")))

    def test_moved_folder_counts_as_not_installed(self):
        with mock.patch.object(godot.GodotAdapter, "_dump", return_value=["こんにちは"]):
            self.game.adapter.install(self.game, log=lambda m: None, translate=self.translate)
        moved = self.d + "_moved"
        shutil.move(self.d, moved)
        self.addCleanup(shutil.rmtree, moved, ignore_errors=True)
        game = games.find_game(os.path.join(moved, "Game.exe"))
        self.assertFalse(game.adapter.is_installed(game))


if __name__ == "__main__":
    unittest.main()
