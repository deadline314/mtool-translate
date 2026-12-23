import json
import os
import shutil
import struct
import tempfile
import unittest
from unittest import mock

import games
from games import wolf
from games.base import Game, InstallError
from translator import read_json

UTF8_HEAD = b"\x00W\x00\x00OLUFC\x00" + b"\x00" * 8
SJIS_HEAD = b"\x00W\x00\x00OL\x00FC\x00" + b"\x00" * 8


def message(*args):
    return {"code": 101, "codeStr": "Message", "stringArgs": list(args)}


def cmd(code, *args):
    return {"code": code, "stringArgs": list(args)}


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def make_dump(folder):
    """模仿 WolfTL create 的輸出。"""
    write(os.path.join(folder, "Game.json"),
          {"Title": "ドロケイ", "TitlePlus": "ver1.0", "MainFont": "しねきゃぷしょん", "SubFonts": ["しねきゃぷしょん", ""]})
    write(os.path.join(folder, "common", "0_会話.json"), {"name": "会話", "commands": [
        message("@1\n\\cdb[0:1:0]\n「こんにちは」\nよろしくね"),
        cmd(102, "はい", "いいえ"),
        cmd(250, "説明です", "アイテム", "薬草", "名前"),        # 0：寫進資料庫的值；1~3：查找用名稱
        cmd(300, "X[共]会話処理", "ありがとう"),               # 0：公共事件名稱
        cmd(150, "Picture/顔.png"),                           # 檔名
        cmd(150, "\\f[50]地下迷宮"),                           # 文字圖片
        cmd(122, "薬草"),                                     # 跟查找名稱一樣：不翻
        cmd(103, "コメントです"),                              # 註解
        cmd(212, "戻り場所"),                                  # 標籤
    ]})
    write(os.path.join(folder, "mps", "Map001.json"),
          {"events": [{"pages": [{"list": [message("村へようこそ"), message("こんにちは")]}]}]})
    write(os.path.join(folder, "db", "DataBase.json"), {"types": [{"name": "アイテム", "fields": [{"name": "名前"}],
          "data": [{"name": "薬草", "data": [{"name": "名前", "value": "薬草"}, {"name": "説明", "value": "体力を回復する"},
                                              {"name": "画像", "value": "Picture/薬草.png"}, {"name": "数", "value": 3}]}]}]})


class DumpTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        make_dump(self.d)

    def test_only_display_text_is_collected(self):
        lines = wolf.Dump(self.d).lines()
        for want in ("「こんにちは」", "よろしくね", "はい", "いいえ", "説明です", "ありがとう", "\\f[50]地下迷宮",
                     "村へようこそ", "体力を回復する", "ドロケイ"):
            self.assertIn(want, lines)
        for skip in ("@1", "X[共]会話処理", "Picture/顔.png", "コメントです", "戻り場所", "アイテム", "名前",
                     "Picture/薬草.png", "しねきゃぷしょん"):
            self.assertNotIn(skip, lines)
        self.assertNotIn("薬草", lines)   # 資料庫查找用的名稱：連資料庫裡同字的值也不翻
        self.assertEqual(lines.count("「こんにちは」"), 1)

    def test_real_file_names_stay_untouched(self):
        """遊戲用「SE/＋變數＋.wav」組檔名：變數裡的檔名、夾在文字裡的圖片路徑翻了就找不到檔案。"""
        data = os.path.join(self.d, "Data")
        for n in ("SE/Ev01タイトル.wav", "BasicData/村へようこそ.dat"):
            os.makedirs(os.path.dirname(os.path.join(data, n)), exist_ok=True)
            open(os.path.join(data, n), "wb").close()
        write(os.path.join(self.d, "common", "1.json"), {"commands": [
            cmd(122, "ev01タイトル"), message("SE/音.ogg\nこれは文字"), message("\\img[MapData/洞窟1.png]どうくつ"), message("<IMAGE/A=背景>")]})
        dump = wolf.Dump(self.d, wolf.file_names(data))
        lines = dump.lines()
        self.assertNotIn("ev01タイトル", lines)
        self.assertNotIn("SE/音.ogg", lines)
        self.assertIn("これは文字", lines)
        self.assertIn("村へようこそ", lines)          # .dat 不算遊戲會用到的檔名
        dump.apply({"ev01タイトル": "標題", "\\img[MapData/洞窟1.png]どうくつ": "\\img[MapData/洞穴1.png]洞穴", "<IMAGE/A=背景>": "<IMAGE/A=背景圖>"})
        cmds = read_json(os.path.join(self.d, "common", "1.json"))["commands"]
        self.assertEqual(cmds[0]["stringArgs"], ["ev01タイトル"])
        self.assertIn("洞窟1.png", cmds[2]["stringArgs"][0])
        self.assertEqual(cmds[3]["stringArgs"], ["<IMAGE/A=背景>"])

    def test_unknown_table_mark_is_swapped_and_restored(self):
        import lz4.block
        body = b"\2\0\0\0" + b"\xfe\xff\xff\xff\xc0\xd4\1\0" + b"abcd" * 9 + b"\xfe\xff\xff\xff\xd0\xfb\1\0" + b"efgh" * 9
        blob = lz4.block.compress(body, store_size=False)
        path = os.path.join(self.d, "CDataBase.dat")
        for head, raw in ((b"\0" * 10 + b"\xc1", body), (b"\0" * 10 + b"\xc4", struct.pack("<II", len(body), len(blob)) + blob)):
            with open(path, "wb") as f:
                f.write(head + raw)
            self.assertEqual(wolf.swap_table_marks(path), [1])
            self.assertEqual(wolf.swap_table_marks(path), [])
            wolf.swap_table_marks(path, back=[1])
            with open(path, "rb") as f:
                new = f.read()[11:]
            if head[10] == 0xC4:
                new = lz4.block.decompress(new[8:], uncompressed_size=len(body))
            self.assertEqual(new, body)

    def test_apply_keeps_structure_and_switches_font(self):
        dump = wolf.Dump(self.d)
        n = dump.apply({"「こんにちは」": "「你好」", "よろしくね": "請多指教", "村へようこそ": "歡迎來到村莊"})
        self.assertEqual(n, 3)
        common = read_json(os.path.join(self.d, "common", "0_会話.json"))
        self.assertEqual(common["commands"][0]["stringArgs"][0], "@1\n\\cdb[0:1:0]\n「你好」\n請多指教")
        self.assertEqual(common["commands"][3]["stringArgs"][0], "X[共]会話処理")
        game = read_json(os.path.join(self.d, "Game.json"))
        self.assertEqual(game["MainFont"], wolf.CHINESE_FONT)
        self.assertEqual(game["SubFonts"], [wolf.CHINESE_FONT, ""])


class FakeTools:
    """假的 UberWolfCli / WolfTL：照真工具的輸入輸出位置產生檔案。"""

    def __init__(self, utf8=True):
        self.head = UTF8_HEAD if utf8 else SJIS_HEAD
        self.calls = []

    def __call__(self, tool, args, log, cwd=None):
        self.calls.append(tool)
        if tool == "unpack":
            for pack in args[1:]:
                base = os.path.splitext(pack)[0]
                if os.path.basename(base) == "Data":  # 整包 Data.wolf
                    for p in wolf.TEXT_PACKS:
                        self._pack(os.path.join(base, p), p)
                    os.makedirs(os.path.join(base, "Picture"))
                else:
                    self._pack(base, os.path.basename(base))
        elif args[0] == "--create":
            make_dump(os.path.join(args[2], "dump"))
        else:  # --patch：把（已翻譯的）dump 內容寫進資料檔，方便檢查有沒有寫回
            out = os.path.join(args[2], "patched", "data", "BasicData")
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(args[2], "dump", "common", "0_会話.json"), encoding="utf-8") as f:
                text = f.read()
            with open(os.path.join(out, "CommonEvent.dat"), "wb") as f:
                f.write(self.head + text.encode("utf-8"))
        return "Done"

    def _pack(self, folder, name):
        os.makedirs(folder, exist_ok=True)
        files = {"BasicData": ("CommonEvent.dat", "Game.dat", "icon.png"), "MapData": ("Map001.mps",)}.get(name, ("説明です.png",))
        for n in files:
            with open(os.path.join(folder, n), "wb") as f:
                f.write(self.head + b"original")


def translate_all(lines, out_path, log, glossary=None):
    done = read_json(out_path) if os.path.exists(out_path) else {}
    done.update({k: done.get(k) or "譯" + k for k in lines})
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(done, f, ensure_ascii=False)
    return {"failed": 0, "stopped": False}


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data = os.path.join(self.root, "Data")
        os.makedirs(self.data)
        open(os.path.join(self.root, "Game.exe"), "wb").close()
        for name in ("BasicData.wolf", "MapData.wolf", "Picture.wolf"):
            with open(os.path.join(self.data, name), "wb") as f:
                f.write(b"DX" + name.encode())
        self.tools = FakeTools()
        patcher = mock.patch.object(wolf, "_run", self.tools)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.game = Game(self.root, wolf.WolfAdapter(), {"exe": "Game.exe", "version": 3.2, "pro": False})

    def data_text(self):
        with open(os.path.join(self.data, "BasicData", "CommonEvent.dat"), encoding="utf-8", errors="replace") as f:
            return f.read()

    def test_install_translates_and_uninstall_restores(self):
        a = self.game.adapter
        msg = a.install(self.game, log=lambda m: None, translate=translate_all)
        self.assertIn("已翻譯", msg)
        self.assertTrue(a.is_installed(self.game))
        self.assertFalse(os.path.exists(os.path.join(self.data, "BasicData.wolf")))  # 改名後遊戲才會讀資料夾
        self.assertTrue(os.path.exists(os.path.join(self.data, "BasicData.wolf" + wolf.BACKUP)))
        self.assertTrue(os.path.exists(os.path.join(self.data, "Picture.wolf")))     # 圖片封包不動
        self.assertIn("譯「こんにちは」", self.data_text())
        self.assertTrue(a.can_uninstall(self.game))
        a.uninstall(self.game)
        self.assertFalse(a.is_installed(self.game))
        self.assertEqual(sorted(os.listdir(self.data)), ["BasicData.wolf", "MapData.wolf", "Picture.wolf"])
        self.assertTrue(os.path.exists(os.path.join(self.root, wolf.WORK, wolf.TRANSLATION_FILE)))  # 譯文保留

    def test_mtool_translations_are_reused(self):
        with open(os.path.join(self.root, "翻譯文件.json"), "w", encoding="utf-8") as f:
            json.dump({"村へようこそ": "歡迎光臨", "「こんにちは」\r\nよろしくね": "「哈囉」\r\n多指教"}, f, ensure_ascii=False)
        self.game.adapter.install(self.game, log=lambda m: None, translate=translate_all)
        done = read_json(os.path.join(self.root, wolf.WORK, wolf.TRANSLATION_FILE))
        self.assertEqual(done["村へようこそ"], "歡迎光臨")
        self.assertEqual(done["よろしくね"], "多指教")  # 多行條目逐行對上
        self.assertEqual(done["はい"], "譯はい")

    @unittest.skipUnless(os.path.exists(r"C:\Windows\Fonts\msjh.ttc"), "要有微軟正黑體")
    def test_game_font_is_kept_and_missing_glyphs_are_added(self):
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen
        from fontTools.ttLib import TTFont
        path = os.path.join(self.root, "しね.ttf")
        fb = FontBuilder(1000, isTTF=True)
        fb.setupGlyphOrder([".notdef", "a"])
        fb.setupCharacterMap({ord("あ"): "a"})
        fb.setupGlyf({n: TTGlyphPen(None).glyph() for n in (".notdef", "a")})
        fb.setupHorizontalMetrics({".notdef": (500, 0), "a": (1000, 0)})
        fb.setupHorizontalHeader(ascent=880, descent=-120)
        fb.setupNameTable({"familyName": "しねきゃぷしょん", "styleName": "Regular"})
        fb.setupOS2()
        fb.setupPost()
        fb.save(path)
        with open(path, "rb") as f:
            before = f.read()
        self.game.adapter.install(self.game, log=lambda m: None, translate=translate_all)
        with TTFont(path) as font:
            self.assertEqual(font["cmap"].getBestCmap()[ord("あ")], "a")        # 原本的字不動
            glyph = font["glyf"][font["cmap"].getBestCmap()[ord("譯")]]
            self.assertGreater(glyph.numberOfContours, 0)
            self.assertLess(glyph.xMax, 1100)                                  # 縮到這個字型的單位
        game = read_json(os.path.join(self.root, wolf.WORK, "dump", "dump", "Game.json"))
        self.assertEqual((game["MainFont"], game["SubFonts"]), ("しねきゃぷしょん", ["しねきゃぷしょん", ""]))
        self.game.adapter.uninstall(self.game)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)

    @unittest.skipUnless(os.path.exists(r"C:\Windows\Fonts\msjh.ttc"), "要有微軟正黑體")
    def test_sjis_game_borrows_unused_codes_and_ships_a_font(self):
        """2.x 的 Shift-JIS 資料：存不進去的字換成借來的編碼，字型裡那個編碼畫的是原本的中文字。"""
        self.tools.head = SJIS_HEAD

        def translate(lines, out_path, log, glossary=None):
            wolf.write_json_atomic(out_path, {s: "你說嗎" for s in lines})
            return {"failed": 0, "stopped": False}
        self.game.adapter.install(self.game, log=lambda m: None, translate=translate)
        self.assertTrue(self.game.adapter.is_installed(self.game))
        with open(os.path.join(self.data, "BasicData", "CommonEvent.dat"), "rb") as f:
            text = f.read()[len(SJIS_HEAD):].decode("utf-8")
        self.assertNotIn("嗎", text)
        text.encode("cp932")        # 全部存得進去
        font = os.path.join(self.root, wolf.wolf_sjis.FONT_FILE)
        with open(font, "rb") as f, open(wolf.wolf_sjis.system_font(), "rb") as g:
            new, old = f.read(), g.read()

        def cmap(data, start):
            n = struct.unpack_from(">H", data, start + 4)[0]
            at = {data[start + 12 + 16 * i:][:4]: struct.unpack_from(">2I", data, start + 20 + 16 * i) for i in range(n)}[b"cmap"]
            return wolf.wolf_sjis._read_cmap(data[at[0]:at[0] + at[1]])
        line = next(s for s in json.loads(text)["commands"][0]["stringArgs"][0].split("\n") if len(s) == 3 and s != "@1")
        new, old = cmap(new, 0), cmap(old, struct.unpack_from(">I", old, 12)[0])
        self.assertEqual([new[ord(c)] for c in line], [old[ord(c)] for c in "你說嗎"])
        self.game.adapter.uninstall(self.game)
        self.assertFalse(os.path.exists(font))

    def test_stopped_translation_restores_game_and_keeps_progress(self):
        def stop(lines, out_path, log, glossary=None):
            translate_all(lines[:2], out_path, log)
            return {"failed": 0, "stopped": True}
        with self.assertRaises(InstallError):
            self.game.adapter.install(self.game, log=lambda m: None, translate=stop)
        self.assertEqual(sorted(os.listdir(self.data)), ["BasicData.wolf", "MapData.wolf", "Picture.wolf"])
        self.assertTrue(os.path.exists(os.path.join(self.root, wolf.WORK, wolf.TRANSLATION_FILE)))

    def test_single_data_wolf_is_fully_unpacked(self):
        for name in os.listdir(self.data):
            os.remove(os.path.join(self.data, name))
        os.rmdir(self.data)
        with open(os.path.join(self.root, "Data.wolf"), "wb") as f:
            f.write(b"DX")
        self.game.adapter.install(self.game, log=lambda m: None, translate=translate_all)
        self.assertTrue(self.game.adapter.is_installed(self.game))
        self.assertIn("譯「こんにちは」", self.data_text())
        self.game.adapter.uninstall(self.game)
        self.assertEqual(sorted(os.listdir(self.root)), ["Data.wolf", "Game.exe", wolf.WORK])

    def test_failed_unpack_leaves_game_untouched(self):
        def broken(tool, args, log, cwd=None):
            os.makedirs(os.path.join(self.data, "BasicData"))
            raise InstallError("UberWolfCli.exe 失敗")
        with mock.patch.object(wolf, "_run", broken), self.assertRaises(InstallError):
            self.game.adapter.install(self.game, log=lambda m: None, translate=translate_all)
        self.assertEqual(sorted(os.listdir(self.data)), ["BasicData.wolf", "MapData.wolf", "Picture.wolf"])


class DetectTest(unittest.TestCase):
    def test_versions_and_limits(self):
        self.assertEqual(wolf.parse_version("3.207.2023.714"), 3.207)
        self.assertEqual(wolf.parse_version("ver2.271"), 2.271)
        a = wolf.WolfAdapter()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        old = Game(d, a, {"version": 2.271, "pro": False})
        self.assertIsNone(a.unsupported_reason(old))
        self.assertIn("Shift-JIS", a.unsupported_reason(Game(d, a, {"version": 2.1, "pro": False})))
        self.assertIn("防解包", a.unsupported_reason(Game(d, a, {"version": 3.717, "pro": True})))
        self.assertIsNone(a.unsupported_reason(Game(d, a, {"version": 3.207, "pro": True})))

    def test_new_pro_pak_installs_and_restores(self):
        """新版 Pro（.pak）：檔頭加密看不到 UTF-8 記號；圖片包裡的檔名不翻，解開的暫存要刪掉。"""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        data = os.path.join(d, "Data")
        os.makedirs(data)
        packs = ["BasicData.pak", "MapData.pak", "Picture.pak"]
        for name in packs + ["../GamePro.exe"]:
            open(os.path.join(data, name), "wb").close()
        g = games.find_game(os.path.join(d, "GamePro.exe"))
        g.info["version"] = 3.722
        self.assertIsNone(g.adapter.unsupported_reason(g))
        tools = FakeTools(utf8=False)
        with mock.patch.object(wolf, "_run", tools):
            g.adapter.install(g, log=lambda m: None, translate=translate_all)
        self.assertTrue(g.adapter.is_installed(g))
        self.assertIsNone(g.adapter.unsupported_reason(games.find_game(os.path.join(d, "GamePro.exe"))))
        with open(os.path.join(data, "BasicData", "CommonEvent.dat"), encoding="utf-8", errors="replace") as f:
            text = f.read()
        self.assertIn("譯「こんにちは」", text)
        self.assertNotIn("譯説明です", text)
        self.assertFalse(os.path.exists(os.path.join(data, "Picture")))
        g.adapter.uninstall(g)
        self.assertEqual(sorted(os.listdir(data)), packs)

    def test_found_through_find_game(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "Data"))
        open(os.path.join(d, "Data", "BasicData.wolf"), "wb").close()
        exe = os.path.join(d, "GamePro.exe")
        open(exe, "wb").close()
        g = games.find_game(exe)
        self.assertEqual(g.adapter.id, "wolf")
        self.assertTrue(g.info["pro"])
        self.assertFalse(g.adapter.install_while_running)


if __name__ == "__main__":
    unittest.main()
