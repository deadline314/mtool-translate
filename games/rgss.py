"""RPG Maker VX Ace（RGSS3）：在腳本裡插一段 mtt_rgss.rb，文字顯示時換成譯文。

- 腳本在加密封包 Game.rgss3a 裡，而且封包優先於資料夾裡的檔案（有些遊戲還會偵測 Data 資料夾就自己關掉），
  所以改的是封包本身：新的 Scripts 接在檔尾，只改它那一筆索引（16 bytes）。解除安裝把那 16 bytes 寫回、截掉檔尾。
- 要翻的文字直接從封包裡的資料檔讀；遊戲資料夾有 MTool 的原文清單／翻譯檔也會一起用上。
- 字型維持遊戲原本的（預設 VL Gothic）；它沒有的繁體字先換成日文字形（說 → 説），
  還是沒有的字由腳本單獨改用微軟正黑體畫（同字級），其他字不受影響。
"""
import base64
import os
import re
import struct
import zlib

from runtime import resource_path
from translator import read_json, write_json_atomic

from . import names
from .base import Adapter, InstallError, exists, listdir
from .rpgmaker import TRANSLATION_FILE, import_mtool_maps
from .rpgmaker_text import MAX_LINE
from translator.text import needs_translation

ARCHIVE, SCRIPTS = "Game.rgss3a", "Data\\Scripts.rvdata2"
STATE = "mtt_rgss_state.json"
SCRIPT_ID = 0x4D545400       # 插進去的那段腳本的編號：認得出來，不跟遊戲自己的撞
DEFAULT_FONT = "VL Gothic"


# ---------------------------------------------------------------- 封包（RGSSAD v3）

def _index(path):
    """([(名稱, 索引位置, 偏移, 大小, 檔案金鑰)], 封包金鑰)"""
    with open(path, "rb") as f:
        if f.read(8) != b"RGSSAD\x00\x03":
            raise InstallError("Game.rgss3a 的格式看不懂，為了不弄壞遊戲，沒有安裝")
        key = (struct.unpack("<I", f.read(4))[0] * 9 + 3) & 0xffffffff
        out = []
        while True:
            pos = f.tell()
            off, size, fk, n = (v ^ key for v in struct.unpack("<4I", f.read(16)))
            if off == 0:
                return out, key
            raw = f.read(n)
            name = bytes(b ^ (key >> 8 * (i % 4)) & 0xff for i, b in enumerate(raw)).decode("utf-8", "replace")
            out.append((name, pos, off, size, fk))


def _xor(data, fk):
    """封包內容的加解密（同一個運算）：每 4 bytes 換一次金鑰。"""
    n = len(data)
    words = struct.unpack(f"<{(n + 3) // 4}I", data + b"\0" * (-n % 4))
    out = []
    for w in words:
        out.append(w ^ fk)
        fk = (fk * 7 + 3) & 0xffffffff
    return struct.pack(f"<{len(out)}I", *out)[:n]


def _entry(path, name=SCRIPTS):
    entries, key = _index(path)
    for e in entries:
        if e[0].lower() == name.lower():
            return e, key
    raise InstallError(f"封包裡找不到 {name}")


def read_entry(path, name=SCRIPTS):
    (_, _, off, size, fk), _ = _entry(path, name)
    with open(path, "rb") as f:
        f.seek(off)
        return _xor(f.read(size), fk)


def replace_entry(path, data, name=SCRIPTS):
    """新內容接在檔尾、改那一筆索引。回傳還原用的 (索引位置, 原本的 16 bytes, 原本的檔案大小)。"""
    (_, pos, _, _, fk), key = _entry(path, name)
    with open(path, "r+b") as f:
        f.seek(pos)
        old = f.read(16)
        f.seek(0, os.SEEK_END)
        end = f.tell()
        f.write(_xor(data, fk))
        f.seek(pos)
        f.write(struct.pack("<3I", end ^ key, len(data) ^ key, fk ^ key) + old[12:])
    return pos, old.hex(), end


def restore_entry(path, pos, old, end):
    with open(path, "r+b") as f:
        f.seek(pos)
        f.write(bytes.fromhex(old))
        f.truncate(end)


# ---------------------------------------------------------------- Ruby Marshal（只處理腳本清單與字串表用得到的）

class Utf8(bytes):
    """Marshal 裡標成 UTF-8 的字串（原樣保留，寫回去一模一樣）。"""


class _Reader:
    def __init__(self, data):
        if data[:2] != b"\x04\x08":
            raise InstallError("Scripts.rvdata2 的格式看不懂")
        self.b, self.i, self.symbols, self.strings = data, 2, [], []

    def int(self):
        c = struct.unpack("b", self.b[self.i:self.i + 1])[0]
        self.i += 1
        if c == 0:
            return 0
        if 4 < c < 128:
            return c - 5
        if -129 < c < -4:
            return c + 5
        n = int.from_bytes(self.b[self.i:self.i + abs(c)], "little")
        self.i += abs(c)
        return n if c > 0 else n - (1 << 8 * abs(c))

    def raw(self):
        n = self.int()
        self.i += n
        return self.b[self.i - n:self.i]

    def obj(self):
        t = self.b[self.i:self.i + 1]
        self.i += 1
        if t == b"[":
            return [self.obj() for _ in range(self.int())]
        if t == b"i":
            return self.int()
        if t == b'"':
            self.strings.append(self.raw())
            return self.strings[-1]
        if t == b"I":
            v, utf = self.obj(), False
            for _ in range(self.int()):
                k, x = self.obj(), self.obj()
                utf = utf or (k == b"E" and x is True)
            return Utf8(v) if utf else v
        if t == b":":
            self.symbols.append(self.raw())
            return self.symbols[-1]
        if t == b";":
            return self.symbols[self.int()]
        if t in (b"T", b"F", b"0"):
            return {b"T": True, b"F": False, b"0": None}[t]
        # 以下只出現在資料檔：讀過去、收集字串就好，不還原成物件
        if t == b"@":
            self.int()
        elif t == b"l":
            self.i += 1
            self.i += self.int() * 2
        elif t in (b"f", b"c", b"m", b"M"):
            self.raw()
        elif t == b"/":
            self.raw()
            self.i += 1
        elif t in (b"{", b"}"):
            for _ in range(self.int() * 2):
                self.obj()
            if t == b"}":
                self.obj()
        elif t in (b"o", b"S"):
            self.obj()
            for _ in range(self.int() * 2):
                self.obj()
        elif t == b"u":
            self.obj()
            self.raw()
        elif t in (b"U", b"e", b"C"):
            self.obj()
            self.obj()
        else:
            raise InstallError(f"遊戲資料裡有看不懂的格式（{t!r}）")
        return None


def _int(n):
    if n == 0:
        return b"\0"
    if 0 < n < 123:
        return bytes([n + 5])
    if -124 < n < 0:
        return struct.pack("b", n - 5)
    out, m = [], n
    while True:
        out.append(m & 0xff)
        m >>= 8
        if m in (0, -1) or len(out) == 4:
            break
    return struct.pack("b", len(out) if n > 0 else -len(out)) + bytes(out)


def dump(obj):
    """{str: str}、[...]、int、bytes → Marshal。str 與 Utf8 寫成 UTF-8 字串。"""
    symbol = []

    def one(o):
        if isinstance(o, bool) or o is None:
            return {True: b"T", False: b"F", None: b"0"}[o]
        if isinstance(o, int):
            return b"i" + _int(o)
        if isinstance(o, (str, Utf8)):
            b = o.encode("utf-8") if isinstance(o, str) else bytes(o)
            tag = b";\x00" if symbol else b":\x06E"
            symbol.append(1)
            return b'I"' + _int(len(b)) + b + b"\x06" + tag + b"T"
        if isinstance(o, bytes):
            return b'"' + _int(len(o)) + o
        if isinstance(o, list):
            return b"[" + _int(len(o)) + b"".join(one(x) for x in o)
        if isinstance(o, dict):
            return b"{" + _int(len(o)) + b"".join(one(k) + one(v) for k, v in o.items())
        raise TypeError(type(o))

    return b"\x04\x08" + one(obj)


def load(data):
    return _Reader(data).obj()


def strings(data):
    """資料檔（.rvdata2）裡所有的字串。"""
    r = _Reader(data)
    r.obj()
    return [bytes(b).decode("utf-8", "replace") for b in r.strings]


# ---------------------------------------------------------------- 字型

def _font_file(root, family):
    want = re.sub(r"[^a-z0-9]", "", family.lower())
    dirs = [os.path.join(root, "Fonts"), os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")]
    for d in dirs:
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else ():
            if n.lower().endswith((".ttf", ".otf")) and re.sub(r"[^a-z0-9]", "", n.lower()).startswith(want):
                return os.path.join(d, n)
    return None


def _font_family(scripts):
    for _, _, code in scripts:
        m = re.search(rb"Font\.default_name\s*=\s*\[?\s*[\"']([^\"']+)", zlib.decompress(code))
        if m:
            return m.group(1).decode("utf-8", "replace")
    return DEFAULT_FONT


def fit_font(mapping, path):
    """字型裡沒有的字換成日文字形（說 → 説）。回傳 (新譯文, 還是沒有的字)：那些字由腳本改用備用字型畫。"""
    if not path:
        return mapping, ""
    from fontTools.ttLib import TTFont
    have = set(TTFont(path, lazy=True).getBestCmap())
    try:
        import opencc
        jp = opencc.OpenCC("t2jp").convert
    except ImportError:
        jp = str
    swap, missing = {}, set()

    def char(c):
        if ord(c) in have or c in "\r\n\t ":
            return c
        if c not in swap:
            alt = jp(c)
            swap[c] = alt if len(alt) == 1 and ord(alt) in have else c
            if swap[c] == c:
                missing.add(c)
        return swap[c]

    return {k: "".join(char(c) for c in v) for k, v in mapping.items()}, "".join(sorted(missing))


# ---------------------------------------------------------------- 文字

KANA = re.compile(r"[\u3040-\u30ff]")


def data_lines(archive):
    """封包裡資料庫與地圖的日文字串，逐行。"""
    out = {}
    for name, _, _, _, _ in _index(archive)[0]:
        n = name.lower()
        if not (n.startswith("data\\") and n.endswith(".rvdata2")) or n == SCRIPTS.lower():
            continue
        try:
            found = strings(read_entry(archive, name))
        except (InstallError, struct.error, IndexError):
            continue                      # 看不懂的資料檔跳過，不影響其他的
        for s in found:
            if not KANA.search(s) and not re.search(r"[\u4e00-\u9fff]", s):
                continue
            for line in s.splitlines():
                line = line.strip()
                if 2 <= len(line) <= MAX_LINE and needs_translation(line, "ja"):
                    out.setdefault(line, None)
    return list(out)


def mtool_lines(folder):
    """MTool「導出原文」的 json（{原文: 譯文}）裡所有原文，不論翻過沒；資料檔讀不到的字串靠它補。"""
    out = {}
    for name in listdir(folder):
        path = os.path.join(folder, name)
        if not name.lower().endswith(".json") or name == TRANSLATION_FILE or os.path.getsize(path) > 200_000_000:
            continue
        try:
            data = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and all(isinstance(v, str) for v in data.values()):
            for k in data:
                for line in k.splitlines():
                    line = line.strip()
                    if 2 <= len(line) <= MAX_LINE and needs_translation(line, "ja"):
                        out.setdefault(line, None)
    return list(out)


def script_lines(scripts):
    """Vocab 之類寫在腳本裡的日文字串（戰鬥訊息的句型）。"""
    out = []
    for _, _, code in scripts:
        text = zlib.decompress(code).decode("utf-8", "replace")
        if "module Vocab" not in text:
            continue
        out += [s for s in re.findall(r'"((?:[^"\\\n]|\\.)*)"', text) if KANA.search(s)]
    return out


def _main_index(scripts):
    for i in range(len(scripts) - 1, -1, -1):
        if b"rgss_main" in zlib.decompress(scripts[i][2]):
            return i
    raise InstallError("找不到遊戲的 Main 腳本")


def build_scripts(scripts, mapping, missing=""):
    with open(resource_path(os.path.join("games", "mtt_rgss.rb")), encoding="utf-8") as f:
        hook = f.read()
    blob = base64.b64encode(zlib.compress(dump(mapping), 9)).decode("ascii")
    escaped = "".join(f"\\u{{{ord(c):x}}}" for c in missing if c not in "]\\^-")
    code = f'MTT_DATA = "{blob}"\nMTT_MISSING = "{escaped}"\n' + hook
    out = [s for s in scripts if s[0] != SCRIPT_ID]
    out.insert(_main_index(out), [SCRIPT_ID, b"MTT_Translate", zlib.compress(code.encode("utf-8"))])
    return dump(out)


# ---------------------------------------------------------------- Adapter

class RgssAdapter(Adapter):
    id, name = "rgss3", "RPG Maker VX Ace"
    install_while_running = False
    needs_translator = True
    quick_install = False

    def detect(self, folder):
        return {} if exists(folder, "Game.ini") and exists(folder, ARCHIVE) else None

    def _state(self, game):
        try:
            return read_json(os.path.join(game.root, STATE))
        except (OSError, ValueError):
            return None

    def is_installed(self, game):
        s = self._state(game)
        return bool(s) and os.path.getsize(os.path.join(game.root, ARCHIVE)) == s.get("size")

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("RPG Maker VX Ace 要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        root, archive = game.root, os.path.join(game.root, ARCHIVE)
        try:
            if self._state(game):
                self.uninstall(game, log)
            listed = mtool_lines(root) + data_lines(archive)
            scripts = load(read_entry(archive))
            lines = list(dict.fromkeys(listed + script_lines(scripts)))
            import_mtool_maps(root, root, log)
            store = os.path.join(root, TRANSLATION_FILE)
            log(f"共 {len(lines):,} 行文字")
            result = names.translate_consistently(store, [], lines, translate, log)
            if result.get("stopped"):
                raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
            mapping = {k: v for k, v in read_json(store).items() if v and v != k}
            mapping, missing = fit_font(mapping, _font_file(root, _font_family(scripts)))
            pos, old, end = replace_entry(archive, build_scripts(scripts, mapping, missing))
            write_json_atomic(os.path.join(root, STATE), {"pos": pos, "old": old, "end": end,
                                                          "size": os.path.getsize(archive)})
        except (OSError, ValueError, zlib.error) as e:
            raise InstallError(f"寫入遊戲資料夾失敗（沒有權限或檔案被鎖住？）：{e}") from e
        done = sum(mapping.get(line, line) != line for line in lines)
        return f"已翻譯 {done:,} / {len(lines):,} 行" + (f"，{len(missing)} 個字遊戲字型沒有、改用微軟正黑體" if missing else "")

    def can_uninstall(self, game):
        return self._state(game) is not None

    def uninstall(self, game, log=print):
        s = self._state(game)
        restore_entry(os.path.join(game.root, ARCHIVE), s["pos"], s["old"], s["end"])
        os.remove(os.path.join(game.root, STATE))
        return f"已還原成原版（譯文留在 {TRANSLATION_FILE}，之後重新安裝不用重翻）"
