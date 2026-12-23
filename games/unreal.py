"""Unreal（IoStore：.utoc + .ucas，UE 4.27 以後）：讀出封包裡有編號的文字，用 Unreal 自己的語言檔（.locres）換成中文。

- 不動遊戲的檔案：只在 <專案>/Content/Localization/Game 放語言檔，引擎會自己讀散檔。
- Oodle 壓縮交給 mtt_oodle.exe（原始碼在 tools/oodle）。
- 字型不用管：遊戲字型沒有的字，引擎自動用內建的 DroidSansFallback 補。
- ponytail: 只收編號是 32 位十六進位的 FText（編輯器自動產生的，幾乎都是）；字串表與寫死的 FString 不處理，
  遇到這種遊戲再加。兩句不同的字共用同一個編號時，語言檔只能翻其中一句。
"""
import os
import re
import struct
import subprocess
import zlib

from runtime import resource_path
from translator import read_json
from translator.text import needs_translation

from . import names
from .base import Adapter, InstallError, listdir

STORE, TOOL = "mtt_translation.json", "mtt_oodle.exe"
CULTURES = ("en", "ja", "zh-Hant", "zh-Hans")   # 只打包英文語系資料的遊戲一律跑 en，其他看系統語言：全放同一份
BATCH = 64 << 20
TOC_MAGIC, PAK_MAGIC = b"-==--==--==--==-", struct.pack("<I", 0x5A6F12E1)
LOCRES_MAGIC = bytes.fromhex("0E147475674A03FC4A15909DC3377F1B")
LOCMETA_MAGIC = bytes.fromhex("4FEE4CA1684855836C4C46BD70DA507C")
KEY = re.compile(rb"(?=!\0\0\0([0-9A-F]{32})\0)")                  # FString：長度 33 + 編號
CODE_TEXT = re.compile(rb"\x29\x01(?=[\x1f\x34])")                 # 藍圖程式碼裡的 EX_TextConst（LocalizedText）
CODE_KEY = re.compile(rb"\x1f([0-9A-F]{32})\0\x1f\0")              # 編號、空的命名空間


# ---------------------------------------------------------------- 讀封包

class Container:
    """一組 .utoc / .ucas。"""

    def __init__(self, toc):
        with open(toc, "rb") as f:
            b = f.read()
        if b[:16] != TOC_MAGIC:
            raise ValueError("不是 .utoc")
        self.path, self.version, self.flags, self._files = toc, b[16], b[80], {}
        head, n, blocks, _, methods, name_len, self.block_size = struct.unpack_from("<7I", b, 20)
        seeds, self.part_size, extra = struct.unpack_from("<IQI", b, 84)
        at = head
        kinds = [b[at + 12 * i + 11] for i in range(n)]
        at += 12 * n
        spans = [(int.from_bytes(b[at + 10 * i:at + 10 * i + 5], "big"), int.from_bytes(b[at + 10 * i + 5:at + 10 * i + 10], "big"))
                 for i in range(n)]
        at += 10 * n + 4 * (seeds + extra)
        # (位置, 壓縮大小, 原始大小, 壓縮方式)
        self.blocks = [(int.from_bytes(b[p:p + 5], "little"), int.from_bytes(b[p + 5:p + 8], "little"),
                        int.from_bytes(b[p + 8:p + 11], "little"), b[p + 11]) for p in range(at, at + 12 * blocks, 12)]
        at += 12 * blocks
        self.methods = ["", *(b[at + name_len * i:at + name_len * (i + 1)].rstrip(b"\0").decode("ascii") for i in range(methods))]
        package = 1 if self.version >= 4 else 2        # UE5 起套件是 1、大型資料是 2；4.27 的套件是 2
        self.packages = [s for s, k in zip(spans, kinds) if k == package and s[1]]

    @property
    def encrypted(self):
        return bool(self.flags & 2)

    def _raw(self, offset, size):
        part, offset = divmod(offset, self.part_size) if self.part_size else (0, offset)
        if part not in self._files:      # 只開一次：每次重開都會被防毒掃描，大檔要等很久
            self._files[part] = open(self.path[:-5] + (f"_s{part}" if part else "") + ".ucas", "rb")
        self._files[part].seek(offset)
        return self._files[part].read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for f in self._files.values():
            f.close()

    def read(self, spans):
        """一次解開多個套件，回傳 [bytes]。"""
        plan, packed = [], []
        for offset, size in spans:
            pieces = []
            for pos, csize, usize, method in self.blocks[offset // self.block_size:(offset + size - 1) // self.block_size + 1]:
                raw, name = self._raw(pos, csize), self.methods[method]
                if name == "Oodle":
                    pieces.append(len(packed))
                    packed.append((raw, usize))
                elif name == "Zlib":
                    pieces.append(zlib.decompress(raw))
                elif not name:
                    pieces.append(raw[:usize])
                else:
                    raise InstallError(f"還不支援 {name} 壓縮的 Unreal 遊戲")
            plan.append((pieces, offset % self.block_size, size))
        opened = _oodle(packed)
        return [b"".join(opened[p] if isinstance(p, int) else p for p in pieces)[skip:skip + size] for pieces, skip, size in plan]

    def batches(self):
        batch, total = [], 0
        for span in self.packages:
            batch.append(span)
            total += span[1]
            if total >= BATCH:
                yield self.read(batch)
                batch, total = [], 0
        if batch:
            yield self.read(batch)


def _oodle(packed):
    if not packed:
        return []
    r = subprocess.run([resource_path(os.path.join("games", TOOL))], capture_output=True,
                       input=b"".join(struct.pack("<II", len(raw), size) + raw for raw, size in packed),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode or len(r.stdout) != sum(size for _, size in packed):
        raise InstallError("解不開遊戲的 Oodle 壓縮資料（檔案損壞，或防毒擋下了 mtt_oodle.exe）")
    out, at = [], 0
    for _, size in packed:
        out.append(r.stdout[at:at + size])
        at += size
    return out


def _fstring(b, at):
    """讀 FString，回傳 (字串, 結束位置)；不像字串就丟 ValueError。"""
    n, = struct.unpack_from("<i", b, at)
    at += 4
    size = n if n >= 0 else -2 * n
    if size > 1 << 16 or at + size > len(b):
        raise ValueError
    text = b[at:at + size].decode("utf-16le" if n < 0 else "latin-1")
    if text and (text[-1] != "\0" or "\0" in text[:-1]):
        raise ValueError
    return text[:-1], at + size


def texts_in(b):
    """套件裡所有的 (編號, 原文)：資料表與介面的 FText 屬性，加上藍圖程式碼裡的文字常數。"""
    if b"_cdi3" in b:          # Live2D 的參數名稱，玩家看不到
        return
    for m in KEY.finditer(b):
        p = m.start()
        # 前面是 FText 的 [種類 0][空的命名空間]；空字串有「長度 0」和「長度 1 + 結尾」兩種寫法
        if b[p - 5:p] == b"\0" * 5 or b[p - 6:p] == b"\0\1\0\0\0\0":
            try:
                yield m.group(1).decode(), _fstring(b, p + 37)[0]
            except (ValueError, struct.error):
                continue
    for m in CODE_TEXT.finditer(b):
        p, wide = m.end() + 1, b[m.end()] == 0x34
        end = b.find(b"\0\0" if wide else b"\0", p)
        while wide and end >= 0 and (end - p) % 2:
            end = b.find(b"\0\0", end + 1)
        key = CODE_KEY.match(b, end + (2 if wide else 1)) if end >= 0 else None
        if key:
            try:
                yield key.group(1).decode(), b[p:end].decode("utf-16le" if wide else "latin-1")
            except ValueError:
                continue


# ---------------------------------------------------------------- 寫語言檔

def _pack(text):
    if not text:
        return struct.pack("<i", 0)
    if text.isascii():
        return struct.pack("<i", len(text) + 1) + text.encode("ascii") + b"\0"
    raw = text.encode("utf-16le") + b"\0\0"
    return struct.pack("<i", -(len(raw) // 2)) + raw


def source_hash(text):
    """引擎用它確認原文沒變過，對不上就不換：每個 UTF-16 單位補成 4 bytes 的 CRC32。"""
    raw = text.encode("utf-16le")
    return zlib.crc32(b"".join(raw[i:i + 2] + b"\0\0" for i in range(0, len(raw), 2)))


def locres(entries):
    """entries：{編號: (原文, 譯文)}。用第 1 版格式（各版引擎都讀得懂，不必算 CityHash）。"""
    texts = list(dict.fromkeys(t for _, t in entries.values()))
    index = {t: i for i, t in enumerate(texts)}
    body = struct.pack("<I", 1) + _pack("") + struct.pack("<I", len(entries)) + b"".join(
        _pack(k) + struct.pack("<Ii", source_hash(s), index[t]) for k, (s, t) in entries.items())
    head = LOCRES_MAGIC + b"\1"
    return head + struct.pack("<q", len(head) + 8 + len(body)) + body + struct.pack("<i", len(texts)) + b"".join(map(_pack, texts))


LOCMETA = LOCMETA_MAGIC + b"\1" + _pack("ja") + _pack("ja/Game.locres") + struct.pack("<i", len(CULTURES)) + b"".join(map(_pack, CULTURES))


# ---------------------------------------------------------------- 轉接器

def _pak_index(path):
    """.pak 的目錄區（沒加密就看得到資料夾名稱）。"""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - 300))
        tail = f.read()
        at = tail.rfind(PAK_MAGIC)
        if at < 0:
            return b""
        start, = struct.unpack_from("<Q", tail, at + 8)
        f.seek(min(start, size))
        return f.read()


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


class UnrealAdapter(Adapter):
    id, name = "unreal-iostore", "Unreal Engine"
    needs_translator = True
    quick_install = False
    install_while_running = False

    def detect(self, folder):
        for project in listdir(folder):
            paks = os.path.join(folder, project, "Content", "Paks")
            files = sorted(n for n in listdir(paks) if n.lower().endswith((".utoc", ".pak")))
            tocs = [os.path.join(paks, n) for n in files if n.lower().endswith(".utoc") and n.lower() != "global.utoc"]
            if tocs:
                return {"tocs": tocs, "paks": [os.path.join(paks, n) for n in files if n.lower().endswith(".pak")],
                        "loc": os.path.join(folder, project, "Content", "Localization", "Game")}
        return None

    def is_installed(self, game):
        loc = game.info["loc"]
        return _read(os.path.join(loc, "Game.locmeta")) == LOCMETA and \
            all(os.path.isfile(os.path.join(loc, c, "Game.locres")) for c in CULTURES)

    def _check_own_languages(self, game):
        """遊戲自己有語言檔時，封包裡的優先，放散檔沒有用。"""
        if any(b"/Localization/Game/" in _pak_index(p) for p in game.info["paks"]):
            zh = any(re.search(rb"/Localization/Game/zh", _pak_index(p)) for p in game.info["paks"])
            raise InstallError("遊戲內建中文，請在遊戲的語言設定裡切換" if zh else "遊戲內建多國語言（沒有中文），還不支援這種 Unreal 遊戲")
        meta = _read(os.path.join(game.info["loc"], "Game.locmeta"))
        if meta is not None and meta != LOCMETA:
            raise InstallError("遊戲資料夾裡已經有別的語言檔，為了不弄壞遊戲，沒有安裝")

    def _extract(self, game, log):
        entries, clash = {}, 0
        for toc in game.info["tocs"]:
            with Container(toc) as box:
                if box.encrypted:
                    raise InstallError("遊戲的資料包有加密，讀不到文字")
                for data in (d for batch in box.batches() for d in batch):
                    for key, text in texts_in(data):
                        if needs_translation(text, "ja"):
                            clash += entries.setdefault(key, text) != text
        if clash:
            log(f"有 {clash} 處文字跟別句共用編號，會維持日文")
        return entries

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("Unreal 遊戲要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        store = os.path.join(game.root, STORE)
        try:
            self._check_own_languages(game)
            log("讀取遊戲文字…")
            entries = self._extract(game, log)
            lines = [p for p in dict.fromkeys(line.strip() for s in entries.values() for line in s.splitlines())
                     if needs_translation(p, "ja")]
            if not lines:
                raise InstallError("遊戲裡找不到能翻的日文（文字可能寫在程式裡或畫成圖片）")
            log(f"共 {len(lines):,} 行文字")
            result = names.translate_consistently(store, [], lines, translate, log)
            if result.get("stopped"):
                raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
            mapping = read_json(store)

            def swap(text):      # 逐行換，縮排與換行照原樣
                return "".join(line.replace(line.strip(), mapping.get(line.strip(), line.strip()), 1) if line.strip() else line
                               for line in text.splitlines(keepends=True))
            data = locres({k: (s, swap(s)) for k, s in entries.items()})
            loc = game.info["loc"]
            for c in CULTURES:
                os.makedirs(os.path.join(loc, c), exist_ok=True)
                with open(os.path.join(loc, c, "Game.locres"), "wb") as f:
                    f.write(data)
            with open(os.path.join(loc, "Game.locmeta"), "wb") as f:
                f.write(LOCMETA)
        except (OSError, ValueError, IndexError, struct.error, zlib.error) as e:
            raise InstallError(f"讀寫遊戲檔案失敗（沒有權限、檔案被鎖住或格式不認得？）：{e}") from e
        done = sum(mapping.get(line, line) != line for line in lines)
        return f"已翻譯 {done:,} / {len(lines):,} 行"

    def can_uninstall(self, game):
        return _read(os.path.join(game.info["loc"], "Game.locmeta")) == LOCMETA

    def uninstall(self, game, log=print):
        loc = game.info["loc"]
        try:
            for c in CULTURES:
                path = os.path.join(loc, c, "Game.locres")
                if os.path.exists(path):
                    os.remove(path)
            os.remove(os.path.join(loc, "Game.locmeta"))
            for folder in (*(os.path.join(loc, c) for c in CULTURES), loc, os.path.dirname(loc)):
                if os.path.isdir(folder) and not os.listdir(folder):
                    os.rmdir(folder)
        except OSError as e:
            raise InstallError(f"還原失敗（檔案被鎖住？）：{e}") from e
        return f"已還原成原版（譯文留在 {STORE}，之後重新安裝不用重翻）"
