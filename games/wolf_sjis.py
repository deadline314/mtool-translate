"""WOLF 2.x 的資料是 Shift-JIS，存不進「你、嗎、這」這類字：借用遊戲沒用到的日文漢字編碼，
再做一個字型，讓那些編碼畫出來是對應的中文字。字型從使用者電腦上的微軟正黑體改出來，放在 Game.exe 旁邊（WOLF 會自動載入）。
"""
import os
import struct

from .base import InstallError

FAMILY, FONT_FILE = "MTT Chinese", "mtt_chinese.ttf"
# 第二個位元組 0x80 以上的漢字：避開跟 \ [ ] < 同碼的位元組
SPARE = [c for lead in (*range(0x9F, 0x87, -1), *range(0xEA, 0xDF, -1)) for trail in range(0x80, 0xFD)
         for c in [bytes((lead, trail)).decode("cp932", "ignore")] if len(c) == 1 and "一" <= c <= "鿿"]
DROP = {"DSIG", "GSUB", "GPOS", "GDEF", "BASE", "EBDT", "EBLC", "EBSC", "meta", "LTSH", "hdmx", "VDMX", "kern"}


def encodable(text):
    try:
        text.encode("cp932")
        return True
    except UnicodeEncodeError:
        return False


def borrow(texts, used):
    """{存不進去的字: 借用的日文漢字}。used：遊戲原文出現過的字，不能借（沒翻到的句子、舊存檔會跟著變）。"""
    need = dict.fromkeys(c for t in texts for c in t if not encodable(c))
    taken = set(used).union(*texts) if texts else set(used)
    spare = [c for c in SPARE if c not in taken]
    if len(need) > len(spare):
        raise InstallError(f"這款用到的中文字太多（{len(need):,} 種存不進去，只剩 {len(spare):,} 個位置）")
    return dict(zip(need, spare))


def _read_cmap(data):
    best = {}
    for i in range(struct.unpack_from(">H", data, 2)[0]):
        platform, _, off = struct.unpack_from(">HHI", data, 4 + 8 * i)
        fmt, out = struct.unpack_from(">H", data, off)[0], {}
        if platform not in (0, 3):
            continue
        if fmt == 12:
            for g in range(struct.unpack_from(">I", data, off + 12)[0]):
                a, b, gid = struct.unpack_from(">3I", data, off + 16 + 12 * g)
                out.update(zip(range(a, b + 1), range(gid, gid + b - a + 1)))
        elif fmt == 4:
            n = struct.unpack_from(">H", data, off + 6)[0] // 2
            ends, starts, deltas, ranges = (struct.unpack_from(f">{n}H", data, off + 14 + k) for k in
                                            (0, 2 * n + 2, 4 * n + 2, 6 * n + 2))
            for j in range(n):
                for c in range(starts[j], min(ends[j], 0xFFFE) + 1):
                    if ranges[j]:
                        at = off + 14 + 6 * n + 2 + 2 * j + ranges[j] + 2 * (c - starts[j])
                        gid = struct.unpack_from(">H", data, at)[0]
                        gid = gid and (gid + deltas[j]) & 0xFFFF
                    else:
                        gid = (c + deltas[j]) & 0xFFFF
                    if gid:
                        out[c] = gid
        best = max(best, out, key=len)
    return best


def _cmap(glyphs):
    """只有一個 Windows Unicode（格式 4）子表的 cmap。"""
    runs = []
    for c in sorted(glyphs):
        if runs and runs[-1][1] == c - 1:
            runs[-1][1] = c
        else:
            runs.append([c, c])
    runs.append([0xFFFF, 0xFFFF])
    n, offsets, ids = len(runs), [], []
    for i, (a, b) in enumerate(runs[:-1]):
        offsets.append(2 * (n - i) + 2 * len(ids))
        ids += [glyphs[c] for c in range(a, b + 1)]
    offsets.append(0)
    power = 2 ** (n.bit_length() - 1)
    body = struct.pack(">4H", 2 * n, 2 * power, power.bit_length() - 1, 2 * (n - power))
    body += struct.pack(f">{n}H", *(b for _, b in runs)) + b"\0\0" + struct.pack(f">{n}H", *(a for a, _ in runs))
    body += struct.pack(f">{n}H", *[0] * (n - 1), 1) + struct.pack(f">{n}H", *offsets) + struct.pack(f">{len(ids)}H", *ids)
    if len(body) + 6 > 0xFFFF:
        raise InstallError("字型的對照表太大")
    return struct.pack(">HHHHI", 0, 1, 3, 1, 12) + struct.pack(">3H", 4, len(body) + 6, 0) + body


def _names(family):
    records, blob = [], b""
    for i, text in ((1, family), (2, "Regular"), (3, family), (4, family), (6, family.replace(" ", ""))):
        raw = text.encode("utf-16-be")
        records.append(struct.pack(">6H", 3, 1, 0x409, i, len(raw), len(blob)))
        blob += raw
    return struct.pack(">3H", 0, len(records), 6 + 12 * len(records)) + b"".join(records) + blob


def _checksum(data):
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


def make_font(source, dest, mapping, family=FAMILY):
    """source 的字型改名成 family、只留 Shift-JIS 的字，其中 mapping 借用的編碼畫成對應的中文字。"""
    with open(source, "rb") as f:
        data = f.read()
    start = struct.unpack_from(">I", data, 12)[0] if data[:4] == b"ttcf" else 0
    tables = {}
    for i in range(struct.unpack_from(">H", data, start + 4)[0]):
        tag, _, off, size = struct.unpack_from(">4s3I", data, start + 12 + 16 * i)
        tables[tag.decode()] = data[off:off + size]
    glyphs = _read_cmap(tables["cmap"])
    missing = [c for c in mapping if ord(c) not in glyphs]
    keep = {c: g for c, g in glyphs.items() if c < 0xFFFF and encodable(chr(c))}
    keep.update({ord(jp): glyphs[ord(zh)] for zh, jp in mapping.items() if ord(zh) in glyphs})
    os2 = bytearray(tables["OS/2"])
    struct.pack_into(">I", os2, 78, struct.unpack_from(">I", os2, 78)[0] | 1 << 17)     # 宣告支援日文，Windows 才肯選這個字型
    head = bytearray(tables["head"])
    struct.pack_into(">I", head, 8, 0)
    tables = {t: d for t, d in tables.items() if t not in DROP}
    tables.update({"cmap": _cmap(keep), "name": _names(family), "OS/2": bytes(os2), "head": bytes(head)})
    n = len(tables)
    power = 2 ** (n.bit_length() - 1)
    out = bytearray(struct.pack(">I4H", 0x00010000, n, power * 16, power.bit_length() - 1, (n - power) * 16) + bytes(16 * n))
    for i, tag in enumerate(sorted(tables)):
        body = tables[tag]
        padded = body + bytes(-len(body) % 4)
        struct.pack_into(">4s3I", out, 12 + 16 * i, tag.encode(), _checksum(padded), len(out), len(body))
        if tag == "head":
            head_at = len(out)
        out += padded
    struct.pack_into(">I", out, head_at + 8, (0xB1B0AFBA - _checksum(bytes(out))) & 0xFFFFFFFF)
    with open(dest, "wb") as f:
        f.write(out)
    return missing


def system_font():
    path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "msjh.ttc")
    if not os.path.exists(path):
        raise InstallError("找不到微軟正黑體（msjh.ttc），做不出中文字型")
    return path
