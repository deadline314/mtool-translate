import os
import shutil
import struct
import tempfile
import unittest
import zlib

import games
from games import clickteam as ct
from games.base import Game, InstallError
from translator import read_json, write_json_atomic

NAMES = ("テストゲーム", "(c)", "C:\\game.mfa")


def z(text):
    return text.encode("utf-16le") + b"\0\0"


def token(kind, body=b""):
    return struct.pack("<hhH", *kind, 6 + len(body)) + body


def expression(*parts):
    """字串＝字串常數，None＝變數，"\\n"＝換行，(物件, 第幾個)＝讀變數字串；中間用 + 接起來。"""
    out = b""
    for n, p in enumerate(parts):
        out += token((0, 2)) if n else b""
        if p is None:
            out += token((-1, 0), b"\1\0\0\0")
        elif p == "\n":
            out += token(ct.NEWLINE)
        elif isinstance(p, tuple):
            out += token(ct.ALT_STRING, struct.pack("<Hhh", p[0], 0, p[1]))
        else:
            out += token(ct.LITERAL, z(p))
    return param(45, struct.pack("<h", 0) + out + b"\0\0\0\0")


def param(code, body):
    return struct.pack("<HH", len(body) + 4, code) + body


def row(kind, num, params, action=True):
    body = struct.pack("<hhHhBBBB", kind, num, 0, 0, 0, 0, len(params), 0) + (b"" if action else b"\0\0") + b"".join(params)
    return struct.pack("<H", len(body) + 2) + body


def event(conditions, actions):
    body = struct.pack("<BBHHhhHH", len(conditions), len(actions), 0, 0, 0, 0, 0, 0) + b"".join(conditions + actions)
    return struct.pack("<h", -len(body) - 2) + body


def events_data():
    """群組開頭 → 顯示文字 → 「停用群組」（位移跨過會變長的文字）。"""
    always = row(-1, -1, [], False)
    start = event([row(-1, -10, [param(38, b"\0\0\7\0")], False)], [])
    text = event([row(-1, -3, [expression("ひみつの合言葉")], False)],
                 [row(3, 88, [expression("[", None, "]でジャンプする", "\n", "ながおしでつよくなる")]),
                  row(44, 132, [expression((1, 0))]), row(3, 88, [expression((2, 0))]), row(3, 1, [expression("内部のなまえ")])])
    link = row(-1, 6, [param(39, struct.pack("<iHH", 0, 7, 0))])
    end = event([always], [link])
    at = len(start) + len(text) + end.index(link) + 14
    end = end[:end.index(link) + 18] + struct.pack("<i", -at) + end[end.index(link) + 22:]
    sections = [start + text, end]
    return (b"ER>>" + bytes(8) + b"ERes" + struct.pack("<I", sum(map(len, sections)))
            + b"".join(b"ERev" + struct.pack("<I", len(s)) + s for s in sections) + b"<<ER")


def text_object(text):
    paragraph = struct.pack("<HHI", 1, 0, 0) + z(text)
    section = struct.pack("<5I", 20 + len(paragraph), 300, 36, 1, 20) + paragraph
    return struct.pack("<I", 64 + len(section)) + bytes(60) + section


def active_object(*strings):
    head = bytearray(60)
    struct.pack_into("<H", head, ct.ALT_STRINGS_AT, 60)
    return bytes(head) + struct.pack("<H", len(strings)) + b"".join(map(z, strings)) + b"TAIL"


def list_object(*lines):
    extension = bytearray(ct.LIST_TEXT)
    struct.pack_into("<H", extension, ct.LIST_COUNT, len(lines))
    body = b"".join(map(z, lines))
    struct.pack_into("<I", extension, 0, len(extension) + len(body))
    head = bytearray(60)
    struct.pack_into("<I", head, 0, 60 + len(extension) + len(body))
    struct.pack_into("<H", head, ct.EXTENSION_AT, 60)
    return bytes(head) + extension + body


SCRIPT = ("[CG]026", "//", "おはようございます", "[VOICE]こえ", "ひみつの合言葉", "", "[END]")


def make_exe(path, magic=b"PAMU", break_checksum=False):
    codec = ct.Codec(NAMES, 291)

    def chunk(cid, flag, data):
        return ct._chunk(cid, flag, codec.pack(cid, flag, data))

    objects = b""
    for handle, kind, data in ((0, 3, text_object("せっていをほぞんする\r\nよろしいですか")),
                               (1, 2, active_object("とびらをしらべるぞ")), (2, 2, active_object("ひみつの合言葉")),
                               (3, 33, list_object(*SCRIPT))):
        objects += chunk(ct.OBJ_HEADER, 3, struct.pack("<Hh", handle, kind) + bytes(12)) \
            + chunk(ct.OBJ_DATA, 3, data) + chunk(ct.LAST, 0, b"")
    font = bytes(12) + struct.pack("<5i8B", -30, 0, 0, 0, 400, 0, 0, 0, 128, 0, 0, 0, 0) + z("ＭＳ Ｐゴシック").ljust(64, b"\0")
    packed = zlib.compress(font, 9)
    extension = b"".join(struct.pack("<hHIII", -(16 + len(z(n))), h, 0, 0, 0) + z(n)
                         for n, h in (("Surface.mfx", 12), ("kclist.mfx", 1)))
    covered = (chunk(ct.EXE_PATH, 1, z("x.exe")) + chunk(ct.EXTENSIONS, 1, struct.pack("<HH", 2, 2) + extension)
               + chunk(ct.OBJECTS, 0, struct.pack("<I", 4) + objects)
               + chunk(ct.FRAME, 0, chunk(0x3335, 1, z("場面")) + chunk(ct.EVENTS, 3, events_data()) + chunk(ct.LAST, 0, b"")))
    value = ct.checksum(covered) ^ 0xD ^ break_checksum
    data = (chunk(ct.APP_NAME, 1, z(NAMES[0])) + chunk(ct.COPYRIGHT, 1, z(NAMES[1])) + chunk(ct.EDITOR_PATH, 1, z(NAMES[2]))
            + covered + chunk(ct.CHECKSUM, 2, struct.pack("<I", value)) + chunk(0x6666, 0, b"IMAGES" * 99)
            + chunk(ct.FONTS, 0, struct.pack("<4I", 1, 1, len(font), len(packed)) + packed)
            + chunk(ct.FONT_OFFSETS, 1, struct.pack("<2I", 264, 0)) + chunk(ct.LAST, 0, b""))
    pe = bytearray(512)
    pe[:2], pe[0x3C], pe[64:68] = b"MZ", 64, b"PE\0\0"
    struct.pack_into("<H", pe, 70, 1)                      # 一個區段、沒有選用標頭
    struct.pack_into("<2I", pe, 64 + 24 + 16, 12, 500)     # 長度 12、位置 500
    pack = ct.PACK_MAGIC + struct.pack("<6I", 32, 0, 0, 0, 0, 1) + struct.pack("<H", 1) + "a".encode("utf-16le") \
        + struct.pack("<2I", 0, 3) + b"dll"
    with open(path, "wb") as f:
        f.write(bytes(pe) + pack + magic + struct.pack("<HHII", 0x302, 0, 3, 291) + data + b"END")


TR = {"{0}でジャンプする": "按{0}就能夠跳得非常非常遠", "ながおしでつよくなる": "長按變強", "とびらをしらべるぞ": "查看門",
      "せっていをほぞんする": "儲存設定", "よろしいですか": "確定嗎", "おはようございます": "早安"}


def translate(lines, out_path, log):
    write_json_atomic(out_path, {k: TR[k] for k in lines})
    return {"failed": 0, "stopped": False}


class ClickteamTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.exe = os.path.join(self.dir, "ゲーム.exe")
        make_exe(self.exe)

    def game(self):
        return games.find_game(self.exe)

    def read(self):
        with open(self.exe, "rb") as f:
            return f.read()

    def test_only_display_text_is_collected(self):
        with ct.FusionFile(self.exe) as f:
            self.assertEqual(sorted(f.lines()), sorted(TR))  # 內部名稱、拿來比較的字串都不在裡面

    def test_install_and_uninstall(self):
        original, g = self.read(), self.game()
        self.assertEqual((g.adapter.id, games.status_of(g)[0]), ("clickteam", games.NOT_INSTALLED))
        g.adapter.install(g, lambda m: None, translate)
        self.assertEqual(games.status_of(g)[0], games.READY)
        with ct.FusionFile(self.exe) as f:                   # 開檔時就驗過結構、群組位移、檢查碼
            texts, starts = [], []
            for data in f._frame_events():
                events = ct.Events(data)
                starts += [target for _, _, target in events.links]
                texts += [[ct._unz(t, 6) for k, t in tokens if k == ct.LITERAL] for _, _, tokens in f._display_rows(events)]
            self.assertEqual(starts, [0])                    # 文字變長了，位移仍指到群組開頭
            self.assertEqual(texts, [["按[", "]就能夠跳得非常非常遠", "長按變強"], [], []])
            objects = {h: d for h, _, d in f._objects()}
            self.assertEqual(ct._paragraphs(objects[0])[2][0][1], "儲存設定\r\n確定嗎")
            self.assertEqual(ct._alt_strings(objects[1])[0][1].rstrip(), "查看門")
            self.assertEqual(len(objects[1]), len(active_object("とびらをしらべるぞ")))
            self.assertEqual(ct._alt_strings(objects[2])[0][1], "ひみつの合言葉")
            lines = ["早安" if x == "おはようございます" else x for x in SCRIPT]
            self.assertEqual(objects[3], list_object(*lines))  # 指令行與長度欄位都要對
            font = zlib.decompress(f._raw(ct.FONTS)[1][16:])
            self.assertEqual((ct._unz(font, 40), struct.unpack_from("<i", font, 12)[0]), (ct.CHINESE_FONT, -27))
        self.assertTrue(self.read().endswith(b"END"))
        g.adapter.uninstall(g)
        self.assertEqual(self.read(), original)
        self.assertEqual(sorted(os.listdir(self.dir)), sorted(["ゲーム.exe", ct.TRANSLATION_FILE]))

    def test_line_is_split_back_around_variables(self):
        def apply(parts, out):
            tokens = ct._tokens(expression(*parts))
            line = ct._lines(tokens)[0]
            src = line.source()
            return src, line.apply(out), [ct._unz(t, 6) for k, t in tokens if k == ct.LITERAL]
        self.assertEqual(apply(["おす[", None, "]でとぶ"], "按{0}跳"), ("おす{0}でとぶ", True, ["按[", "]跳"]))
        self.assertEqual(apply(["あ", "い", None], "甲{0}"), ("あい{0}", True, ["甲", ""]))
        self.assertFalse(apply([None, "でとぶ"], "按{0}跳")[1])   # 變數前面沒有字串可以放「按」
        self.assertFalse(apply(["あ", None, "い", None, "う"], "{1}甲{0}")[1])

    def test_outer_brackets_follow_the_original(self):
        for source, translated, want in (
                ("【ユキ】", "[小雪]", "【小雪】"),             # [ 開頭會被當成腳本指令
                ("「おはよう」", "早安", "「早安」"),
                ("「おはよう", "「早安」", "「早安"),             # 台詞接到下一行，還沒結束
                ("またね」", "「再見」", "再見」"),
                ("『本』", "「書」", "『書』"),
                ("「斧」を手に入れた", "得到了「斧頭」", "得到了「斧頭」"),
                ("斧を手に入れた", "[斧頭]到手了", "【斧頭】到手了"),
                ("[↑]をおす", "[↑]按下", "[↑]按下"),
                ("「」", "", "「」"), ("あ", "啊", "啊")):
            self.assertEqual(ct.keep_brackets(source, translated), want)

    def test_unknown_or_damaged_files_are_refused_untouched(self):
        make_exe(self.exe, break_checksum=True)
        before, g = self.read(), self.game()
        with self.assertRaises(InstallError):
            g.adapter.install(g, lambda m: None, translate)
        self.assertEqual(self.read(), before)
        self.assertEqual(os.listdir(self.dir), ["ゲーム.exe"])
        make_exe(self.exe, magic=b"PAME")
        self.assertEqual(games.status_of(self.game())[0], games.UNSUPPORTED)

    def test_stopped_translation_keeps_game(self):
        before, g = self.read(), self.game()
        with self.assertRaises(InstallError):
            g.adapter.install(g, lambda m: None, lambda lines, out, log: {"stopped": True})
        self.assertEqual(self.read(), before)

    def test_game_update_needs_reinstall(self):
        g = self.game()
        g.adapter.install(g, lambda m: None, translate)
        with open(self.exe, "ab") as f:
            f.write(b"new version")
        self.assertFalse(g.adapter.is_installed(g))
        self.assertIsNone(ct.ClickteamAdapter().detect(tempfile.gettempdir() + "/沒有這個資料夾"))


if __name__ == "__main__":
    unittest.main()
