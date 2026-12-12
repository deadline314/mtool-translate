"""從 Unity 遊戲的資料檔抽出日文字串，給整批預翻用；譯文寫成 XUnity 的文字翻譯檔，句子一出現就是中文。

不解析 Unity 的物件結構（IL2CPP 版沒有型別資訊），只找「長度＋UTF-8 內容」的序列化字串，Mono／IL2CPP、各版本都適用。
抽不到的（執行中組出來的句子、自訂封裝）照常由 XUnity 在遊戲中即時翻譯。遊戲檔案只讀不改。
"""
import glob
import io
import json
import logging
import lzma
import os
import re
import struct

from translator.text import needs_translation

from .base import listdir
from .rpgmaker_text import KANA, NOT_TEXT, nested_strings

log = logging.getLogger(__name__)
MAX_STRING = 200_000          # 整份劇本可能是一個字串
MAX_LINE = 400
MAX_LOOKBACK = 4000           # 從第一個假名往前找長度欄位的距離
MAX_FILE = 1_500_000_000      # 太大的檔案不讀，避免吃光記憶體
KANA_UTF8 = re.compile(rb"\xe3[\x81-\x83][\x80-\xbf]")
UTF16_TEXT = re.compile(rb"(?:[\x20-\x7e\n\r]\x00|[\x00-\xff][\x30-\x9f\xff]){2,}")
SERIALIZED = ("level", "sharedassets", "resources.assets", "globalgamemanagers")


def serialized_strings(data):
    """序列化資料裡含假名的字串：4 位元組對齊，前面是長度。"""
    end = 0
    for m in KANA_UTF8.finditer(data):
        p = m.start()
        if p < end:
            continue
        for q in range(p - p % 4, max(3, p - MAX_LOOKBACK), -4):
            n = int.from_bytes(data[q - 4:q], "little")
            if not p - q < n <= MAX_STRING or q + n > len(data):
                continue
            try:
                text = bytes(data[q:q + n]).decode("utf-8")
            except UnicodeDecodeError:
                continue
            if not any(ord(c) < 32 and c not in "\r\n\t" for c in text):
                yield text
                end = q + n
                break


def _cstr(f):
    out = bytearray()
    while (c := f.read(1)) not in (b"\0", b""):
        out += c
    return out.decode("utf-8", "replace")


def _unpack(data, size, method):
    if method == 0:
        return data
    if method == 1:
        props, dict_size = data[0], struct.unpack_from("<I", data, 1)[0]
        spec = {"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": props % 9, "lp": props // 9 % 5, "pb": props // 45}
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[spec]).decompress(data[5:], size)
    if method in (2, 3):
        import lz4.block
        return lz4.block.decompress(data, uncompressed_size=size)
    raise ValueError(f"不認得的壓縮方式 {method}")


def bundle_data(path):
    """UnityFS 封包（data.unity3d、AssetBundle）解壓後的每個資料檔；貼圖與音訊（.resS、.resource）不解。"""
    with open(path, "rb") as f:
        if f.read(8) != b"UnityFS\0":
            return
        version = struct.unpack(">I", f.read(4))[0]
        _cstr(f), _cstr(f)
        _, packed, size, flags = struct.unpack(">qIII", f.read(20))
        if version >= 7:
            f.seek(-f.tell() % 16, os.SEEK_CUR)
        start = f.tell()
        if flags & 0x80:                       # 目錄放在檔尾
            f.seek(-packed, os.SEEK_END)
        info = io.BytesIO(_unpack(f.read(packed), size, flags & 0x3F))
        f.seek(start if flags & 0x80 else start + packed)
        if flags & 0x200:
            f.seek(-f.tell() % 16, os.SEEK_CUR)
        info.seek(16)
        blocks, pos, offset = [], f.tell(), 0
        for _ in range(struct.unpack(">i", info.read(4))[0]):
            raw, comp, bflags = struct.unpack(">IIH", info.read(10))
            blocks.append((offset, raw, pos, comp, bflags & 0x3F))
            offset, pos = offset + raw, pos + comp
        for _ in range(struct.unpack(">i", info.read(4))[0]):
            begin, length, _ = struct.unpack(">qqI", info.read(20))
            if _cstr(info).lower().endswith((".ress", ".resource")) or length > MAX_FILE:
                continue
            buf, first = bytearray(), None
            for off, raw, at, comp, method in blocks:
                if off + raw <= begin or off >= begin + length:
                    continue
                first = off if first is None else first
                f.seek(at)
                buf += _unpack(f.read(comp), raw, method)
            if first is not None:
                yield bytes(buf[begin - first:begin - first + length])


def _metadata_strings(data):
    """IL2CPP 程式裡的字串常數（global-metadata.dat v24～v31）。"""
    if data[:4] != b"\xaf\x1b\xb1\xfa" or struct.unpack_from("<i", data, 4)[0] > 31:
        return
    table, table_size, base, base_size = struct.unpack_from("<4i", data, 8)
    for p in range(table, min(table + table_size, len(data) - 8), 8):
        n, index = struct.unpack_from("<Ii", data, p)
        if 0 < n <= MAX_LINE * 4 and 0 <= index <= base_size - n:
            yield data[base + index:base + index + n].decode("utf-8", "ignore")


def _read(path):
    if os.path.getsize(path) > MAX_FILE:
        return b""
    with open(path, "rb") as f:
        return f.read()


def strings(folder):
    """遊戲裡所有含假名的字串（可能重複）。個別檔案讀不懂就跳過。"""
    for name in listdir(folder):
        data_dir = os.path.join(folder, name)
        if not name.endswith("_Data") or not os.path.isdir(data_dir):
            continue
        jobs = []
        for n in listdir(data_dir):
            if n.startswith(SERIALIZED) and not n.endswith((".resS", ".resource")):
                jobs.append((n, lambda p: serialized_strings(_read(p))))
        jobs.append(("data.unity3d", lambda p: (s for d in bundle_data(p) for s in serialized_strings(d))))
        for p in glob.glob(os.path.join(glob.escape(data_dir), "StreamingAssets", "**", "*"), recursive=True):
            if os.path.isfile(p):
                rel = os.path.relpath(p, data_dir)
                if p.lower().endswith((".txt", ".csv", ".tsv", ".json", ".xml", ".ks")):
                    jobs.append((rel, lambda p: [_read(p).decode("utf-8-sig", "ignore")]))
                else:
                    jobs.append((rel, lambda p: (s for d in bundle_data(p) for s in serialized_strings(d))))
        jobs.append((os.path.join("il2cpp_data", "Metadata", "global-metadata.dat"), lambda p: _metadata_strings(_read(p))))
        for n in listdir(os.path.join(data_dir, "Managed")):
            if n.startswith("Assembly-CSharp") and n.endswith(".dll"):
                jobs.append((os.path.join("Managed", n),
                             lambda p: (m.group().decode("utf-16-le", "ignore") for m in UTF16_TEXT.finditer(_read(p)))))
        for rel, read in jobs:
            path = os.path.join(data_dir, rel)
            if not os.path.isfile(path):
                continue
            try:
                yield from (s for s in read(path) if KANA.search(s))
            except Exception as e:             # 格式五花八門：一個檔壞掉不影響其他檔
                log.warning("unity text: skip %s: %s: %s", path, type(e).__name__, e)


def pieces(text):
    """字串在畫面上可能出現的樣子：JSON 取裡面的字串；表格取每一格；其他取每一行。"""
    if text[:1] in "{[":
        try:
            for s in nested_strings(json.loads(text)):
                yield from s.splitlines()
            return
        except (ValueError, RecursionError):
            pass
    for line in text.splitlines():
        if "\t" in line or line.count(",") >= 2:
            yield from (c.strip().strip('"') for c in re.split(r"[\t,]", line))
        else:
            yield line


def lines(found):
    """要翻的每一行：去重、照出現順序。found 是 strings() 的結果。"""
    seen = {}
    for text in found:
        for s in pieces(text):
            s = s.strip()
            if 2 <= len(s) <= MAX_LINE and KANA.search(s) and not NOT_TEXT.search(s) and needs_translation(s, "ja"):
                seen.setdefault(s, None)
    return list(seen)


def _escape(s):
    return s.replace("\\", "\\\\").replace("=", "\\=").replace("\r", "\\r").replace("\n", "\\n")


def write_xunity(path, found, mapping):
    """寫成 XUnity 的「原文=譯文」。多行的整段也各寫一條（畫面上是整段一起顯示）。回傳條數。"""
    out = {k: v for k, v in mapping.items() if v and v != k}
    for text in found:
        if "\n" in text and len(text) <= MAX_LINE * 2:
            parts = re.split(r"(\r?\n)", text.strip())
            done = [p if not KANA.search(p) else out.get(p.strip()) for p in parts]
            if None not in done:
                out.setdefault(text.strip(), "".join(done))
    out = {k: v for k, v in out.items() if "//" not in k + v}   # // 在這個格式裡是註解
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="\n") as f:
        f.writelines(f"{_escape(k)}={_escape(v)}\n" for k, v in out.items())
    os.replace(tmp, path)
    return len(out)
