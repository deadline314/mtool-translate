"""TyranoScript：只換文字不動結構；三種封裝都能裝、能還原。"""
import json
import os
import struct
import tempfile
import unittest
import zipfile

import games
from games import tyrano
from translator import read_json, write_json_atomic

SCENE = "\n".join([
    "*start|はじまり",
    "; コメントのまま",
    "#ミオ:smile",
    "おはよう、[emb exp=\"f.you\"]さん。[l][r]",
    '[glink text="はい" target="*はい" storage="a.ks"]',
    "[if exp=\"f.who == 'ミオ'\"]",
    "@ptext text='タイトル' layer=1",
    "[iscript]",
    "f.label = 'なまえ'; // メモ",
    "if (f.mode === 'よる') f.mode = 'よる';",
    "[endscript]",
    "",
])
ZH = {"ミオ": "澪", "おはよう、[emb exp=\"f.you\"]さん。": "早安，[emb exp=\"f.you\"]同學。", "はい": "是",
      "タイトル": "標'題", "なまえ": "名字", "よる": "夜晚"}
FILES = {"tyrano/tyrano.js": "// engine", "data/system/Config.tjs": ";userFace = メイリオ;\n", "data/scenario/first.ks": SCENE,
         "data/others/a.js": "if (kag.stat.f.chara_name == 'ミオ') {}", "index.html": "<head></head>",
         "tyrano/font.css": '@font-face{font-family:"ab";src:url(a.ttf)}', "data/bgimage/はい.png": "x"}


def fake_translate(lines, store, log=print, glossary=None):
    old = read_json(store) if os.path.exists(store) else {}
    write_json_atomic(store, {**old, **{s: ZH.get(s, s) for s in lines}})
    return {"stopped": False, "failed": 0}


def read(*path):
    with open(os.path.join(*path), "rb") as f:
        return f.read()


def make_zip(root):
    path = os.path.join(root, "game.exe")
    with open(path, "wb") as f:
        f.write(b"MZ" + b"\0" * 100)
    with zipfile.ZipFile(path, "a") as z:
        for n, s in FILES.items():
            z.writestr(n, s)
    open(os.path.join(root, "nw.pak"), "w").close()


def make_asar(root):
    tree, blob = {"files": {}}, b""
    for n, s in FILES.items():
        node = tree
        *dirs, last = n.split("/")
        for d in dirs:
            node = node["files"].setdefault(d, {"files": {}})
        node["files"][last] = {"size": len(s.encode()), "offset": "%012d" % len(blob)}
        blob += s.encode()
    raw = json.dumps(tree, ensure_ascii=False).encode()
    pad = -len(raw) % 4
    os.makedirs(os.path.join(root, "resources"))
    with open(os.path.join(root, "resources", "app.asar"), "wb") as f:
        f.write(struct.pack("<4I", 4, len(raw) + pad + 8, len(raw) + pad + 4, len(raw)) + raw + b"\0" * pad + blob)


def make_folder(root):
    for n, s in FILES.items():
        path = os.path.join(root, *n.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(s)


def snapshot(root):
    return {os.path.relpath(os.path.join(d, f), root): read(d, f)
            for d, _, fs in os.walk(root) for f in fs if tyrano.WORK not in d}


class ScriptTest(unittest.TestCase):
    def test_only_display_text_changes(self):
        files = {n: s for n, s in FILES.items() if tyrano.is_text_file(n)}
        keys = tyrano.key_strings(files, FILES)
        self.assertIn("よる", keys)
        out = tyrano.Script(ZH.get, keys).file("data/scenario/first.ks", SCENE).split("\n")
        self.assertEqual(out[0], "*start|はじまり")
        self.assertEqual(out[2], "#ミオ:smile")      # 劇本拿這個名字來比對，所以不翻
        self.assertEqual(out[3], "早安，[emb exp=\"f.you\"]同學。[l][r]")
        self.assertEqual(out[4], '[glink text="是" target="*はい" storage="a.ks"]')
        self.assertEqual(out[6], "@ptext text='標’題' layer=1")
        self.assertEqual(out[8], "f.label = '名字'; // メモ")
        self.assertEqual(out[9], "if (f.mode === 'よる') f.mode = 'よる';")

    def test_speaker_name_and_its_check_change_together(self):
        files = {"data/scenario/a.ks": "#ミオ\n", "data/others/a.js": FILES["data/others/a.js"]}
        keys = tyrano.key_strings(files, files)
        walk = tyrano.Script(ZH.get, keys)
        self.assertEqual([walk.file(n, s) for n, s in files.items()], ["#澪\n", "if (kag.stat.f.chara_name == '澪') {}"])


class PackTest(unittest.TestCase):
    def test_install_and_restore(self):
        for make in (make_zip, make_asar, make_folder):
            with self.subTest(make.__name__), tempfile.TemporaryDirectory() as root:
                make(root)
                before = snapshot(root)
                game = games.find_game(os.path.join(root, "game.exe"), [os.path.dirname(root)])
                self.assertEqual((game.adapter.id, games.status_of(game)[0]), ("tyrano", games.NOT_INSTALLED))
                for _ in range(2):      # 重裝從原檔做起，不會拿譯文再翻一次
                    game.adapter.install(game, lambda *a: None, fake_translate)
                    self.assertEqual(games.status_of(game)[0], games.READY)
                    files = self.live(root, game.info["box"])
                    self.assertIn("早安", files["data/scenario/first.ks"])
                    self.assertIn("JhengHei", files["tyrano/font.css"])
                    self.assertIn("メイリオ", files["index.html"])
                    self.assertIn('"よる": "夜晚"', files["index.html"])      # 拿來比對的值不翻，顯示時才換
                    self.assertEqual(files["data/bgimage/はい.png"], "x")
                game.adapter.uninstall(game)
                self.assertEqual(snapshot(root), before)
                self.assertEqual(games.status_of(game)[0], games.NOT_INSTALLED)

    def live(self, root, box):
        """照遊戲的讀法讀現在的檔案（不看備份）。"""
        if isinstance(box, tyrano._Zip):
            with zipfile.ZipFile(box.path) as z:
                return {n: z.read(n).decode() for n in z.namelist()}
        if isinstance(box, tyrano._Asar):
            data = read(box.path)
            _, size, _, length = struct.unpack("<4I", data[:16])
            out = {}
            for n, e in box._walk(json.loads(data[16:16 + length])):
                if e.get("unpacked"):
                    raw = read(box.loose, *n.split("/"))
                    self.assertEqual(len(raw), e["size"])
                else:
                    raw = data[8 + size + int(e["offset"]):][:e["size"]]
                out[n] = raw.decode()
            return out
        return {n: read(root, *n.split("/")).decode() for n in FILES}


if __name__ == "__main__":
    unittest.main()
