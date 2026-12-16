import json
import os
import tempfile
import unittest

import games
from games.twofish import decrypt_cbc


class TwofishTest(unittest.TestCase):
    def test_published_vectors(self):
        """Twofish 論文附的測試向量（128、192、256 位元金鑰）。"""
        for key, plain, cipher in (
            ("9F589F5CF6122C32B6BFEC2F2AE8C35A", "D491DB16E7B1C39E86CB086B789F5419", "019F9809DE1711858FAAC3A3BA20FBC3"),
            ("0123456789ABCDEFFEDCBA98765432100011223344556677", "00" * 16, "CFD1D2E5A9BE9CDF501F13B892BD2248"),
            ("0123456789ABCDEFFEDCBA987654321000112233445566778899AABBCCDDEEFF", "00" * 16, "37527BE0052334B89F0CFCCAE87CFA20"),
        ):
            self.assertEqual(decrypt_cbc(bytes.fromhex(key), bytes(16), bytes.fromhex(cipher)).hex().upper(), plain)


class InstallTest(unittest.TestCase):
    def test_only_shown_text_changes_and_restore(self):
        project = {"textList": [{"id": 1, "name": "会話", "folder": True, "children": [
            {"id": 2, "name": "会話1", "fontId": 5, "text": {"ja_JP": "こんにちは"}}]}],
            "fontList": [{"id": 5, "fontName": "a", "localeSettings": {"ja_JP": {"fontName": "a"}}}, {"id": 6, "fontName": "a"}],
            "objectList": [{"name": "プレイヤー"}]}
        with tempfile.TemporaryDirectory() as root:
            for d in ("data", "fonts"):
                os.makedirs(os.path.join(root, "Resources", d))
            path = os.path.join(root, "Resources", "data", "project.json")
            for p, s in ((path, json.dumps(project)), (os.path.join(root, "libcocos2d.dll"), "")):
                with open(p, "w", encoding="utf-8") as f:
                    f.write(s)
            game = games.find_game(os.path.join(root, "player.exe"), [os.path.dirname(root)])

            def translate(lines, store, log=print, glossary=None):
                games.pgmmv.write_json_atomic(store, {s: "你好" for s in lines})
                return {"stopped": False}
            for _ in range(2):
                game.adapter.install(game, lambda *a: None, translate)
                self.assertEqual(games.status_of(game)[0], games.READY)
                new = games.pgmmv.read_json(path)
                self.assertEqual(new["textList"][0]["children"][0]["text"], {"ja_JP": "你好"})
                self.assertEqual(new["objectList"], project["objectList"])
                self.assertEqual(new["fontList"][1], project["fontList"][1])
            game.adapter.uninstall(game)
            self.assertEqual(games.pgmmv.read_json(path), project)


if __name__ == "__main__":
    unittest.main()
