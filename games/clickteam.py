"""Clickteam Fusion 2.5（Multimedia Fusion）：整個遊戲是一個 exe，把文字翻好、寫成新的 exe 換上去。

流程（遊戲要關著）：解析 exe 尾端的遊戲資料 → 抽出畫面上的文字 → 翻譯（譯文存在遊戲資料夾的 mtt_translation.json，
可直接編輯，中斷了下次接著翻）→ 寫成新 exe → 原本的 exe 改名成 *.mtt-backup。還原就是把它改回來。

exe 結構：執行檔本體 → 擴充套件包（PACK）→ "PAMU" 標頭 → 一連串區塊（編號、旗標、長度、內容）。
旗標 0 原樣、1 壓縮、2 加密、3 壓縮再加密；金鑰由遊戲名稱、版權、專案路徑算出來。
改完文字長度會變，有三個地方要跟著改，少一個遊戲就打不開或卡死：
- 各層的長度欄位。
- 「啟用／停用群組」動作裡存的是到群組開頭的位移。
- 0x2242 檢查碼：啟動時比對，不符就直接結束。
不認得的版本一律拒絕安裝（先確認原檔能原樣重組、檢查碼算得出來才動手），不做出壞掉的遊戲。

畫成圖片的字翻不到。
"""
import os
import re
import shutil
import struct
import zlib

from translator import read_json, write_json_atomic
from translator.text import needs_translation

from .base import Adapter, InstallError, listdir
from .others import OCR_HINT

PACK_MAGIC = b"wwwwI\x87G\x12"
BACKUP = ".mtt-backup"
TRANSLATION_FILE = "mtt_translation.json"
STATE_FILE = "mtt_fusion.json"           # 記錄換上去的 exe 大小：遊戲更新過（大小不同）就要重裝
CHINESE_FONT = "Microsoft JhengHei"      # Windows 內建；日文字型多半缺繁中字
FONT_SCALE = 0.9                         # 正黑體行高 1.33 倍，縮小才放得進原本的文字框
JAPANESE_FONTS = ("ＭＳ Ｐゴシック", "ＭＳ ゴシック", "ＭＳ Ｐ明朝", "ＭＳ 明朝", "MS PGothic", "MS Gothic", "MS PMincho",
                  "MS Mincho", "MS UI Gothic", "メイリオ", "Meiryo UI", "Meiryo", "游ゴシック", "Yu Gothic")
COPY_SIZE = 1 << 24

# 區塊編號
APP_NAME, EDITOR_PATH, COPYRIGHT, EXE_PATH = 0x2224, 0x222E, 0x223B, 0x222F
OBJECTS, EXTENSIONS, CHECKSUM, FRAME, LAST = 0x2229, 0x2234, 0x2242, 0x3333, 0x7F7F
FONT_OFFSETS, FONTS = 0x5556, 0x6667
OBJ_HEADER, OBJ_DATA, EVENTS = 0x4444, 0x4446, 0x333D
# 物件種類
ACTIVE, TEXT, FIRST_EXTENSION = 2, 3, 32
# 事件
EXPRESSION_PARAMS, GROUP_LINK = (22, 23, 27, 45), 39
SET_TEXT = (TEXT, 88)
# ponytail: 擴充物件的動作編號各有意義，只收確認過會顯示文字的；遇到沒翻到的擴充再加
DISPLAY_ACTIONS = {"surface.mfx": 132}
LITERAL, NEWLINE, COMMA, CLOSE = (-1, 3), (-1, 47), (-1, -3), (-1, -2)
ALT_STRING = (ACTIVE, 19)                # 運算式：讀物件的「變數字串」
ALT_STRINGS_AT = 40                      # 物件標頭裡，變數字串區段的位移放在第 40 位元組
LIST_EXTENSION = "kclist.mfx"            # 清單物件：常拿來放整個劇情腳本，一行台詞、一行指令
EXTENSION_AT = 12                        # 物件標頭裡，擴充資料的位移放在第 12 位元組
LIST_COUNT, LIST_TEXT = 272, 290         # 清單的擴充資料裡：行數、第一行的位置
COMMAND_RE = re.compile(r"//|\[[A-Z0-9_]+\]")  # 腳本指令（[CG]026、//）：遊戲靠它運作，不是文字

VAR_RE = re.compile(r"\{\d+\}")
LEAD_RE, TAIL_RE = re.compile(r"[ 　]*[\]」】][ 　]*"), re.compile(r"[ 　]*[\[「【][ 　]*$")
LINE_SPLIT = re.compile(r"(\r?\n)")
UNKNOWN_FORMAT = "這個版本的 Clickteam Fusion 資料格式認不出來。" + OCR_HINT
BRACKETS = dict(zip("「『【（〔《〈［[(“", "」』】）〕》〉］])”"))
_PARSE_ERRORS = (struct.error, IndexError, ValueError, zlib.error, UnicodeDecodeError)


def _z(text):
    return text.encode("utf-16le") + b"\0\0"


def _unz(data, at=0):
    """data[at:] 開頭的 UTF-16 字串（到 \\0\\0 為止）。"""
    end = at
    while data[end:end + 2] not in (b"\0\0", b"", b"\0"):
        end += 2
    return data[at:end].decode("utf-16le")


def _unwrap(text):
    """(開頭括號, 中間, 結尾括號)。只算包住整句的：「斧」を拿った 的括號是句子裡的，不算；台詞跨行時可能只有一邊。"""
    head = tail = ""
    close = BRACKETS.get(text[:1])
    if close and text.find(close) in (-1, len(text) - 1):
        head, text = text[0], text[1:]
    opening = next((o for o, c in BRACKETS.items() if text[-1:] == c), None)
    if opening and opening not in text:
        text, tail = text[:-1], text[-1]
    return head, text, tail


def keep_brackets(source, translated):
    """外層括號一律照原文。機翻會把【名字】換成 [名字]、漏掉「」；腳本開頭的 [ 是指令，換錯遊戲會當成指令執行。"""
    head, _, tail = _unwrap(source)
    out = head + _unwrap(translated)[1] + tail
    if out[:1] == "[" and source[:1] != "[":
        out = out.replace("[", "【", 1).replace("]", "】", 1)
    return out


# ---------------------------------------------------------------- 加密、壓縮、檢查碼

def _ror(x):
    return ((x << 7) | (x >> 1)) & 255


def _key_table(names, seed=54):
    """由名稱算出 RC4 的初始表；金鑰自帶的檢查碼不符回傳 None。"""
    key = bytearray(b"".join(bytes(b for b in n.encode("utf-16le") if b) for n in names)[:128])
    n = len(key)
    key += bytes(257 - n)
    total = rot = seed
    for i in range(n + 1):
        rot = _ror(rot)
        key[i] ^= rot
        total = (total + key[i] * ((rot & 1) + 2)) & 255
    key[n + 1] = total
    table, check, rot, at, j, first, ok = list(range(256)), seed, seed, 0, 0, True, False
    for i in range(256):
        rot = _ror(rot)
        if first:
            check = (check + key[at] * (3 if rot & 1 else 2)) & 255
        if rot == key[at]:
            if first:
                ok = check == key[at + 1]
            rot, at, first = _ror(seed), 0, False
        j = (j + (rot ^ key[at]) + table[i]) & 255
        table[i], table[j] = table[j], table[i]
        at += 1
    return table if ok else None


def _rc4(table, data):
    s, i, j, out = table[:], 0, 0, bytearray(data)
    for n in range(len(out)):
        i = (i + 1) & 255
        j = (j + s[i]) & 255
        s[i], s[j] = s[j], s[i]
        out[n] ^= s[(s[i] + s[j]) & 255]
    return out


class Codec:
    """區塊內容的解開與包回。"""

    def __init__(self, names, build):
        app, copyright_, editor = names
        self.build = build
        # 新版（build 285 起）與舊版只差串接順序；金鑰自帶檢查碼，哪個對就用哪個
        self.table = _key_table((app, copyright_, editor)) or _key_table((editor, app, copyright_))

    def _crypt(self, data):
        if self.table is None:
            raise InstallError("這款遊戲的加密金鑰算不出來。" + OCR_HINT)
        return _rc4(self.table, data)

    def _odd(self, cid, data):
        if cid & 1 and self.build > 284 and data:
            data[0] ^= (cid & 255) ^ (cid >> 8)
        return data

    def unpack(self, cid, flag, data):
        if flag == 0:
            return data
        if flag == 1:
            return zlib.decompress(data[8:])
        body = self._crypt(self._odd(cid, bytearray(data[4:] if flag == 3 else data)))
        return zlib.decompress(body[4:]) if flag == 3 else bytes(body)

    def pack(self, cid, flag, data):
        if flag == 0:
            return data
        if flag == 2:
            return bytes(self._odd(cid, self._crypt(data)))
        z = zlib.compress(data, 9)
        size, body = struct.pack("<I", len(data)), struct.pack("<I", len(z)) + z
        return size + (body if flag == 1 else bytes(self._odd(cid, self._crypt(body))))


def checksum(data):
    """引擎啟動時對「0x222F 開頭到 0x2242 之前」算的檢查碼：每次左旋 1 位再相加。"""
    total = 0
    for at in range(0, len(data), 0x8000):  # 引擎一次讀 32 KB，不滿 4 位元組的尾巴逐位元組加
        part = data[at:at + 0x8000]
        words = len(part) // 4
        for v in (*struct.unpack_from(f"<{words}I", part), *part[words * 4:]):
            total = ((total << 1 | total >> 31) + v) & 0xFFFFFFFF
    return total


def _chunks(data, at=0):
    while at + 8 <= len(data):
        cid, flag, size = struct.unpack_from("<HHI", data, at)
        yield cid, flag, data[at + 8:at + 8 + size]
        at += 8 + size
        if cid == LAST:
            return


def _chunk(cid, flag, data):
    return struct.pack("<HHI", cid, flag, len(data)) + data


# ---------------------------------------------------------------- 事件

class Group:
    """一個事件：rows 是 [是不是動作, 標頭, [參數…]]。"""

    def __init__(self, data):
        self.head, self.rows, at = data[2:16], [], 16
        conditions, actions = data[2], data[3]
        for n in range(conditions + actions):
            size, end = struct.unpack_from("<H", data, at)[0], at
            head = 16 if n < conditions else 14
            params, at = [], at + head
            for _ in range(data[end + 12]):
                length = struct.unpack_from("<H", data, at)[0]
                params.append(data[at:at + length])
                at += length
            if at != end + size:
                raise ValueError("event row size")
            self.rows.append([n >= conditions, data[end + 2:end + head], params])
        self.tail = data[at:]

    def to_bytes(self):
        out = bytearray(self.head)
        for _, head, params in self.rows:
            body = head + b"".join(params)
            out += struct.pack("<H", len(body) + 2) + body
        out += self.tail
        return struct.pack("<h", -len(out) - 2) + out

    def param_positions(self, start):
        at = start + 16
        for row in self.rows:
            at += len(row[1]) + 2
            for i, p in enumerate(row[2]):
                yield at, row[2], i
                at += len(p)


class Events:
    """一個畫面的全部事件。群組位移在讀進來時換成「指到第幾個事件」，寫回時重算。"""

    def __init__(self, data):
        at = data.find(b"ERes")
        self.prefix, self.suffix, self.sections, self.links = data, b"", [], []
        if at < 0 or data[at + 8:at + 12] != b"ERev":  # 沒有事件的畫面
            return
        self.prefix, at = data[:at], at + 8
        while data[at:at + 4] == b"ERev":
            end = at + 8 + struct.unpack_from("<I", data, at + 4)[0]
            at += 8
            section = []
            while at < end:
                size = -struct.unpack_from("<h", data, at)[0]
                if size <= 0:
                    raise ValueError("event size")
                section.append(Group(data[at:at + size]))
                at += size
            self.sections.append(section)
        self.suffix = data[at:]
        starts = {s: n for n, (s, _) in enumerate(self._placed())}
        for start, group in self._placed():
            for pos, params, i in group.param_positions(start):
                if struct.unpack_from("<H", params[i], 2)[0] == GROUP_LINK:
                    offset = struct.unpack_from("<i", params[i], 4)[0]
                    if offset:
                        self.links.append((params, i, starts[pos + offset]) if pos + offset in starts else None)
        if None in self.links:
            raise ValueError("group link")

    def groups(self):
        return [g for s in self.sections for g in s]

    def _placed(self):
        at = 0
        for g in self.groups():
            yield at, g
            at += len(g.to_bytes())

    def to_bytes(self):
        if not self.sections:
            return self.prefix
        placed = list(self._placed())
        where = {(id(params), i): pos for start, g in placed for pos, params, i in g.param_positions(start)}
        for params, i, target in self.links:
            offset = placed[target][0] - where[id(params), i]
            params[i] = params[i][:4] + struct.pack("<i", offset) + params[i][8:]
        bodies = [b"".join(g.to_bytes() for g in s) for s in self.sections]
        return (self.prefix + b"ERes" + struct.pack("<I", sum(map(len, bodies)))
                + b"".join(b"ERev" + struct.pack("<I", len(b)) + b for b in bodies) + self.suffix)


def _is_expression(param):
    return struct.unpack_from("<H", param, 2)[0] in EXPRESSION_PARAMS


def _tokens(param):
    """運算式參數 → [(類別, 編號), 原始位元組]…；最後一個是結尾（含後面的補齊）。"""
    out, at = [], 6
    while True:
        kind = struct.unpack_from("<hh", param, at)
        if kind == (0, 0):
            return [*out, (kind, param[at:])]
        size = struct.unpack_from("<H", param, at + 4)[0]
        if size < 6:
            raise ValueError("token size")
        out.append((kind, param[at:at + size]))
        at += size


def _literal(text):
    body = _z(text)
    return LITERAL, struct.pack("<hhH", *LITERAL, 6 + len(body)) + body


class Line:
    """運算式裡的一行：字串 + 變數 + 字串…。整行一起翻（變數寫成 {0} {1}），翻完再拆回各個字串。

    gaps[i] 是第 i 個變數前面那一段：組成它的字串在 tokens 裡的位置。"""

    def __init__(self, tokens):
        self.gaps, self.texts, self.edges = [[]], [], []
        self.tokens = tokens

    def add(self, index, is_text):
        if is_text:
            self.gaps[-1].append(index)
        elif self.gaps[-1] or len(self.gaps) == 1:  # 連續的變數（函式與它的參數）算一個
            self.gaps.append([])

    def source(self):
        self.texts, self.edges, last = [], [], len(self.gaps) - 1
        for n, gap in enumerate(self.gaps):
            text = "".join(_unz(self.tokens[i][1], 6) for i in gap)
            head = LEAD_RE.match(text) if n else None         # 包住變數的括號跟著變數走，不送去翻
            head = head.group() if head else ""
            text = text[len(head):]
            tail = TAIL_RE.search(text) if n < last else None
            tail = tail.group() if tail else ""
            self.texts.append(text[:len(text) - len(tail)])
            self.edges.append((head, tail))
        return "".join(("{%d}" % (n - 1) if n else "") + t for n, t in enumerate(self.texts))

    def apply(self, translated):
        """寫回譯文；變數順序變了或文字跑到沒有字串的位置就放棄，回傳 False。"""
        parts = VAR_RE.split(translated)
        if VAR_RE.findall(translated) != ["{%d}" % i for i in range(len(self.gaps) - 1)] or \
                any(p.strip() and not g for p, g in zip(parts, self.gaps)):
            return False
        for gap, part, (head, tail) in zip(self.gaps, parts, self.edges):
            for n, i in enumerate(gap):
                self.tokens[i] = _literal(head + part + tail if n == 0 else "")
        return True


def _lines(tokens):
    lines = [Line(tokens)]
    for n, (kind, _) in enumerate(tokens):
        if kind == NEWLINE:
            lines.append(Line(tokens))
        elif kind[0] != 0:                                    # 類別 0 是加減乘除
            argument = COMMA in (tokens[n - 1][0] if n else None, tokens[n + 1][0]) or tokens[n + 1][0] == CLOSE
            lines[-1].add(n, kind == LITERAL and not argument)  # 函式的參數不是畫面上的文字
    return lines


# ---------------------------------------------------------------- 物件

def _alt_strings(data):
    """物件的變數字串：[(位置, 文字)]。"""
    at = struct.unpack_from("<H", data, ALT_STRINGS_AT)[0] if len(data) > ALT_STRINGS_AT + 2 else 0
    out = []
    if at and at + 2 <= len(data):
        count, at = struct.unpack_from("<H", data, at)[0], at + 2
        for _ in range(count):
            text = _unz(data, at)
            out.append((at, text))
            at += len(_z(text))
    return out


def _paragraphs(data):
    """文字物件的段落：(區段開頭, 標頭 16 位元組, [(字型與顏色 8 位元組, 文字)])；不認得回傳 None。"""
    for at in range(4, len(data) - 20):
        size, _, _, count, first = struct.unpack_from("<5I", data, at)
        if size == len(data) - at and 0 < count < 10000 and first == 16 + 4 * count:
            offsets = struct.unpack_from(f"<{count}I", data, at + 16)
            return at, data[at:at + 16], [(data[at + o:at + o + 8], _unz(data, at + o + 8)) for o in offsets]
    return None


def _with_paragraphs(data, found, texts):
    at, head, paragraphs = found
    table, body = b"", b""
    for (style, _), text in zip(paragraphs, texts):
        table += struct.pack("<I", 16 + 4 * len(paragraphs) + len(body))
        body += style + _z(text)
    out = data[:at] + struct.pack("<I", 16 + len(table) + len(body)) + head[4:] + table + body
    return struct.pack("<I", struct.unpack_from("<I", data)[0] + len(out) - len(data)) + out[4:]


def _list_lines(data):
    """清單物件：(擴充資料的位置, [每一行])；沒有內容或格式不合回傳 None。"""
    at = struct.unpack_from("<H", data, EXTENSION_AT)[0] if len(data) > EXTENSION_AT + 2 else 0
    if not at or at + LIST_TEXT > len(data) or struct.unpack_from("<I", data, at)[0] != len(data) - at:
        return None
    count = struct.unpack_from("<H", data, at + LIST_COUNT)[0]
    body = data[at + LIST_TEXT:]
    lines = body.decode("utf-16le", "replace").split("\0")
    return (at, lines[:-1]) if count and len(lines) == count + 1 and b"".join(map(_z, lines[:-1])) == body else None


def _with_list_lines(data, at, lines):
    body = data[at + 4:at + LIST_TEXT] + b"".join(map(_z, lines))
    size = at + 4 + len(body)
    return (struct.pack("<I", struct.unpack_from("<I", data)[0] + size - len(data)) + data[4:at]
            + struct.pack("<I", size - at) + body)


def _chinese_font(data, at):
    """data[at:] 是 LOGFONTW：換成中文字型、依比例縮小。"""
    height = struct.unpack_from("<i", data, at)[0]
    return (data[:at] + struct.pack("<i", round(height * FONT_SCALE)) + data[at + 4:at + 23] + b"\x01"  # 1＝預設字元集
            + data[at + 24:at + 28] + CHINESE_FONT.encode("utf-16le").ljust(64, b"\0") + data[at + 92:])


def _swap_fonts(data):
    """擴充物件自己存的字型：靠字型名稱找。"""
    for name in JAPANESE_FONTS:
        at = data.find(_z(name)) - 28
        if at >= 0 and 4 <= abs(struct.unpack_from("<i", data, at)[0]) <= 300 and len(data) >= at + 92:
            data = _chinese_font(data, at)
    return data


# ---------------------------------------------------------------- 整個 exe

def _pe_end(f):
    """執行檔本體的結尾（最後一個區段之後）。"""
    f.seek(0)
    head = f.read(4096)
    if head[:2] != b"MZ":
        return 0
    pe = struct.unpack_from("<I", head, 0x3C)[0]
    count, optional = struct.unpack_from("<H", head, pe + 6)[0], struct.unpack_from("<H", head, pe + 20)[0]
    return max(sum(struct.unpack_from("<2I", head, pe + 24 + optional + 40 * i + 16)) for i in range(count))


def find_data(path):
    """回傳 (標頭 4 個字, build, 第一個區塊的位置)；不是 Fusion 的 exe 回傳 None。認得出是 Fusion 但讀不懂：標頭給空的。"""
    try:
        with open(path, "rb") as f:
            at = _pe_end(f)
            f.seek(at)
            if not at or f.read(8) != PACK_MAGIC:
                return None
            try:
                count = struct.unpack("<6I", f.read(24))[5]
                for _ in range(count):
                    f.seek(struct.unpack("<H", f.read(2))[0] * 2, os.SEEK_CUR)
                    f.seek(struct.unpack("<2I", f.read(8))[1], os.SEEK_CUR)
                head = f.read(16)
                return head[:4], struct.unpack_from("<I", head, 12)[0], f.tell()
            except struct.error:
                return b"", 0, 0
    except (OSError, struct.error, ValueError):
        return None


class FusionFile:
    """讀原檔、抽文字、寫新檔。用 with 開關。"""

    def __init__(self, path, src_lang="ja"):
        found = find_data(path)
        if not found or found[0] != b"PAMU":
            raise InstallError(UNKNOWN_FORMAT)
        self.path, self.src_lang, (_, self.build, self.start) = path, src_lang, found
        self.f, self.chunks, at = open(path, "rb"), [], self.start
        size = os.path.getsize(path)
        try:
            while at + 8 <= size:
                self.f.seek(at)
                cid, flag, length = struct.unpack("<HHI", self.f.read(8))
                self.chunks.append((cid, flag, length, at + 8))
                at += 8 + length
                if cid == LAST:
                    break
            if not self.chunks or self.chunks[-1][0] != LAST:
                raise InstallError(UNKNOWN_FORMAT)
            self.end = at
            plain = Codec(("", "", ""), self.build)           # 名稱本身沒加密
            names = [_unz(plain.unpack(c, *self._raw(c))) if self._has(c) else "" for c in (APP_NAME, COPYRIGHT, EDITOR_PATH)]
            self.codec = Codec(names, self.build)
            kinds = {name: FIRST_EXTENSION + handle for handle, name in self._extensions()}
            self.list_kind = kinds.get(LIST_EXTENSION)
            self.show = {SET_TEXT} | {(kinds[n], action) for n, action in DISPLAY_ACTIONS.items() if n in kinds}
            self._check_original()
        except _PARSE_ERRORS as e:
            self.f.close()
            raise InstallError(UNKNOWN_FORMAT) from e
        except InstallError:
            self.f.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()

    def _find(self, cid):
        return next((c for c in self.chunks if c[0] == cid), None)

    _has = _find

    def _read(self, at, size):
        self.f.seek(at)
        return self.f.read(size)

    def _raw(self, cid):
        _, flag, size, at = self._find(cid)
        return flag, self._read(at, size)

    def _extensions(self):
        """[(編號, 小寫檔名)]"""
        if not self._has(EXTENSIONS):
            return
        data = self.codec.unpack(EXTENSIONS, *self._raw(EXTENSIONS))
        at = 4
        for _ in range(struct.unpack_from("<H", data)[0]):
            size, handle = struct.unpack_from("<hH", data, at)
            yield handle, _unz(data, at + 16).lower()
            at += abs(size)

    def _check_original(self):
        """原檔要能原樣重組、檢查碼要算得出來；做不到就是不認得的版本，不能動它。"""
        for events in self._frame_events():
            if Events(events).to_bytes() != events:
                raise InstallError(UNKNOWN_FORMAT)
        if self._has(CHECKSUM):
            if not self._has(EXE_PATH):
                raise InstallError(UNKNOWN_FORMAT)
            begin, end = self._find(EXE_PATH)[3] - 8, self._find(CHECKSUM)[3] - 8
            stored = struct.unpack("<I", self.codec.unpack(CHECKSUM, *self._raw(CHECKSUM)))[0] ^ 0xD
            if checksum(self._read(begin, end - begin)) != stored:
                raise InstallError(UNKNOWN_FORMAT)

    def _frame_events(self):
        for cid, _, size, at in self.chunks:
            if cid == FRAME:
                for c, flag, data in _chunks(self._read(at, size)):
                    if c == EVENTS:
                        yield self.codec.unpack(c, flag, data)

    # ---- 抽文字

    def _wanted(self, text):
        return needs_translation(text, self.src_lang)

    def _display_rows(self, events):
        """會顯示文字的動作：(參數清單, 第幾個, 運算式)。"""
        for group in events.groups():
            for is_action, head, params in group.rows:
                if is_action and struct.unpack_from("<hh", head) in self.show:
                    for i, p in enumerate(params):
                        if _is_expression(p):
                            yield params, i, _tokens(p)

    def _objects(self):
        """(編號, 種類, 內容)"""
        if not self._has(OBJECTS):
            return
        _, data = self._raw(OBJECTS)
        handle = kind = None
        for cid, flag, body in self._object_chunks(data):
            if cid == OBJ_HEADER:
                handle, kind = struct.unpack_from("<Hh", self.codec.unpack(cid, flag, body))
            elif cid == OBJ_DATA and kind in (ACTIVE, TEXT, self.list_kind):
                yield handle, kind, self.codec.unpack(cid, flag, body)

    @staticmethod
    def _object_chunks(data):
        at = 4
        for _ in range(struct.unpack_from("<I", data)[0]):
            for chunk in _chunks(data, at):
                yield chunk
                at += 8 + len(chunk[2])

    def lines(self):
        """要翻的句子（不重複、照出現順序）。也順便決定哪些變數字串會顯示在畫面上。"""
        out, read, internal = {}, set(), set()
        for data in self._frame_events():
            events = Events(data)
            shown = set()
            for params, i, tokens in self._display_rows(events):
                shown.add((id(params), i))
                out.update(dict.fromkeys(s for s in (x.source() for x in _lines(tokens)) if self._wanted(s)))
                read |= {(struct.unpack_from("<H", t, 6)[0], struct.unpack_from("<h", t, 10)[0])
                         for kind, t in tokens if kind == ALT_STRING and len(t) >= 12}
            for group in events.groups():  # 拿來比較、查找的字串：同名的變數字串翻了，遊戲邏輯會壞
                for _, _, params in group.rows:
                    for i, p in enumerate(params):
                        if _is_expression(p) and (id(params), i) not in shown:
                            internal |= {_unz(t, 6) for kind, t in _tokens(p) if kind == LITERAL}
        objects, self.script = list(self._objects()), {}
        self.alt = {text for handle, kind, data in objects if kind == ACTIVE
                    for slot, (_, text) in enumerate(_alt_strings(data))
                    if (handle, slot) in read and self._wanted(text)} - internal
        out.update(dict.fromkeys(sorted(self.alt)))
        for _, kind, data in objects:
            if kind == TEXT:
                for _, text in (_paragraphs(data) or (0, 0, ()))[2]:
                    out.update(dict.fromkeys(x for x in LINE_SPLIT.split(text) if self._wanted(x)))
            elif kind == self.list_kind:
                self.script.update(dict.fromkeys(x for x in (_list_lines(data) or (0, ()))[1]
                                                 if self._wanted(x) and not COMMAND_RE.match(x) and x not in internal))
        out.update(self.script)
        return list(out)

    # ---- 寫新檔

    def _new_object(self, kind, data, tr):
        if kind == TEXT:
            found = _paragraphs(data)
            if found:
                texts = ["".join(tr.get(x, x) for x in LINE_SPLIT.split(t)) for _, t in found[2]]
                if texts != [t for _, t in found[2]]:
                    self.changed += 1
                    return _with_paragraphs(data, found, texts)
        elif kind == ACTIVE:
            # ponytail: 變數字串後面還有別的資料，只在原長度內改；譯文比原文長就保留原文（中文通常比較短）
            for at, text in _alt_strings(data):
                new = tr.get(text, text) if text in self.alt else text
                if new != text and len(_z(new)) <= len(_z(text)):
                    self.changed += 1
                    body = _z(new + " " * (len(_z(text)) // 2 - len(_z(new)) // 2))
                    data = data[:at] + body + data[at + len(body):]
        elif kind >= FIRST_EXTENSION:
            data = _swap_fonts(data)
            found = _list_lines(data) if kind == self.list_kind else None
            if found:
                new = [tr.get(x, x) if x in self.script else x for x in found[1]]
                self.changed += sum(a != b for a, b in zip(new, found[1]))
                data = _with_list_lines(data, found[0], new)
        return data

    def _new_objects(self, data, tr):
        out, kind = [data[:4]], None
        for cid, flag, body in self._object_chunks(data):
            if cid == OBJ_HEADER:
                kind = struct.unpack_from("<h", self.codec.unpack(cid, flag, body), 2)[0]
            elif cid == OBJ_DATA and (kind in (ACTIVE, TEXT) or kind >= FIRST_EXTENSION):
                old = self.codec.unpack(cid, flag, body)
                new = self._new_object(kind, old, tr)
                if new != old:
                    body = self.codec.pack(cid, flag, new)
            out.append(_chunk(cid, flag, body))
        return b"".join(out)

    def _new_frame(self, data, tr):
        out = []
        for cid, flag, body in _chunks(data):
            if cid == EVENTS:
                events = Events(self.codec.unpack(cid, flag, body))
                before = self.changed
                for params, i, tokens in self._display_rows(events):
                    done = [x for x in _lines(tokens) if x.source() in tr and x.apply(tr[x.source()])]
                    if done:
                        self.changed += len(done)
                        new = params[i][2:6] + b"".join(t for _, t in tokens)
                        params[i] = struct.pack("<H", len(new) + 2) + new
                if self.changed > before:
                    body = self.codec.pack(cid, flag, events.to_bytes())
            out.append(_chunk(cid, flag, body))
        return b"".join(out)

    def _new_fonts(self):
        """回傳 {區塊編號: 新內容}：字型改了，字型的位置表也要跟著改。"""
        if not self._has(FONTS) or not self._has(FONT_OFFSETS):
            return {}
        _, data = self._raw(FONTS)
        flag, packed = self._raw(FONT_OFFSETS)
        raw = self.codec.unpack(FONT_OFFSETS, flag, packed)
        table, out, at = list(struct.unpack(f"<{len(raw) // 4}I", raw)), data[:4], 4
        for _ in range(struct.unpack_from("<I", data)[0]):
            handle, size, packed_size = struct.unpack_from("<3I", data, at)
            body = data[at + 12:at + 12 + packed_size]
            font = zlib.decompress(body)                      # 12 位元組標頭 + LOGFONTW
            name = _unz(font, 40)
            if font[35] == 128 or name in JAPANESE_FONTS or self._wanted(name):  # 128＝Shift-JIS 字元集
                font = _chinese_font(font, 12)
                body = zlib.compress(font, 9)
            base = table[handle - 1] - at                     # 表格是「區塊內位置 + 固定值」
            table[handle - 1] = base + len(out)
            at += 12 + packed_size
            out += struct.pack("<3I", handle, len(font), len(body)) + body
        return {FONTS: out, FONT_OFFSETS: self.codec.pack(FONT_OFFSETS, flag, struct.pack(f"<{len(table)}I", *table))}

    def write(self, out_path, tr):
        """寫出譯好的 exe，回傳改了幾處文字。要先呼叫過 lines()。"""
        self.changed, fonts = 0, self._new_fonts()
        with open(out_path, "w+b") as w:
            w.write(self._read(0, self.start))
            begin = None
            for cid, flag, size, at in self.chunks:
                if cid == EXE_PATH:
                    begin = w.tell()
                if cid == OBJECTS:
                    w.write(_chunk(cid, flag, self._new_objects(self._read(at, size), tr)))
                elif cid == FRAME:
                    w.write(_chunk(cid, flag, self._new_frame(self._read(at, size), tr)))
                elif cid in fonts:
                    w.write(_chunk(cid, flag, fonts[cid]))
                elif cid == CHECKSUM:
                    end = w.tell()
                    w.seek(begin)
                    value = checksum(w.read(end - begin)) ^ 0xD
                    w.seek(end)
                    w.write(_chunk(cid, flag, self.codec.pack(cid, flag, struct.pack("<I", value))))
                else:
                    w.write(struct.pack("<HHI", cid, flag, size))
                    self._copy(w, at, size)
            self._copy(w, self.end, os.path.getsize(self.path) - self.end)
        return self.changed

    def _copy(self, w, at, size):
        self.f.seek(at)
        while size > 0:
            part = self.f.read(min(size, COPY_SIZE))
            if not part:
                raise InstallError("讀取遊戲檔案中斷，請確認檔案完整")
            w.write(part)
            size -= len(part)


# ---------------------------------------------------------------- 安裝、還原

def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return -1


def _state(root):
    try:
        state = read_json(os.path.join(root, STATE_FILE))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


class ClickteamAdapter(Adapter):
    id = "clickteam"
    name = "Clickteam Fusion"
    install_while_running = False   # 遊戲就是那個 exe，開著換不掉
    needs_translator = True
    quick_install = False

    def detect(self, folder):
        found = []
        for n in listdir(folder):
            if n.lower().endswith(".exe"):
                data = find_data(os.path.join(folder, n))
                if data:
                    found.append((_size(os.path.join(folder, n)), n, data))
        if not found:
            return None
        ours = _state(folder).get("exe")         # 裝過的就是那一個；否則取最大的：遊戲本體帶著全部圖片聲音
        _, name, (magic, build, _) = max(found, key=lambda x: (x[1] == ours, x[0]))
        return {"exe": name, "build": build, "magic": magic}

    def describe(self, game):
        build = game.info.get("build")
        return f"Clickteam Fusion{f'（build {build}）' if build else ''}"

    def unsupported_reason(self, game):
        magic = game.info.get("magic")
        if magic == b"PAME":
            return "這款是舊版（非 Unicode）的 Clickteam Fusion，中文字存不進去。" + OCR_HINT
        return None if magic == b"PAMU" else UNKNOWN_FORMAT

    def is_installed(self, game):
        state, exe = _state(game.root), os.path.join(game.root, game.info["exe"])
        return (state.get("exe") == game.info["exe"] and state.get("size") == _size(exe)
                and os.path.exists(exe + BACKUP))

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("Clickteam Fusion 要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        reason = self.unsupported_reason(game)
        if reason:
            raise InstallError(reason)
        exe = os.path.join(game.root, game.info["exe"])
        installed = self.is_installed(game)
        source, new = exe + BACKUP if installed else exe, exe + ".mtt-new"
        free = shutil.disk_usage(game.root).free
        if free < _size(source) * 1.05:
            raise InstallError(f"磁碟空間不夠：要 {_size(source) / 1e9:.1f} GB，只剩 {free / 1e9:.1f} GB")
        try:
            log("抽出遊戲文字…")
            with FusionFile(source) as f:
                lines = f.lines()
                if not lines:
                    raise InstallError("這款遊戲沒有存成文字的內容（多半是畫成圖片），沒辦法自動翻譯。" + OCR_HINT)
                log(f"共 {len(lines):,} 行要翻")
                out_path = os.path.join(game.root, TRANSLATION_FILE)
                result = translate(lines, out_path, log)
                if result.get("stopped"):
                    raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
                log("寫成新的遊戲執行檔…")
                changed = f.write(new, {k: keep_brackets(k, v) for k, v in read_json(out_path).items() if v and v != k})
            with FusionFile(new):  # 寫出來的檔案要能整個重新讀過（結構、群組位移、檢查碼）才換上去
                pass
            if not installed:
                os.replace(exe, exe + BACKUP)
            try:
                os.replace(new, exe)
            except OSError:
                if not installed:
                    os.replace(exe + BACKUP, exe)
                raise
        except _PARSE_ERRORS as e:
            raise InstallError(UNKNOWN_FORMAT) from e
        except OSError as e:
            raise InstallError(f"換不了遊戲執行檔，請確認遊戲已經關掉：{e}") from e
        finally:
            if os.path.exists(new):
                os.remove(new)
        write_json_atomic(os.path.join(game.root, STATE_FILE), {"exe": game.info["exe"], "size": _size(exe)})
        failed = f"，{result['failed']:,} 行翻譯失敗保留原文" if result.get("failed") else ""
        return f"已翻譯 {changed:,} 處文字{failed}（畫成圖片的字不會翻）"

    def can_uninstall(self, game):
        return self.is_installed(game)

    def uninstall(self, game, log=print):
        exe = os.path.join(game.root, game.info["exe"])
        if not self.is_installed(game):
            raise InstallError("找不到這次安裝留下的原檔，沒辦法還原")
        try:
            os.replace(exe + BACKUP, exe)
            os.remove(os.path.join(game.root, STATE_FILE))
        except OSError as e:
            raise InstallError(f"還原失敗，請確認遊戲已經關掉：{e}") from e
        return f"已還原成原版（譯文留在 {TRANSLATION_FILE}，之後重新安裝不用重翻）"
