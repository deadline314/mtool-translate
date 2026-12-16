"""Twofish 解密，純 Python：Pixel Game Maker MV 的資料檔用它加密。演算法照公開規格。"""
import struct

_T = ("817D6F320B59ECA4ECB81235F4A6709DBA5E6D90C8F32471D7F4126E9B3085CA",
      "28BDF76E31940AC51E2B4C376DA5F9084C75169A0ED82B3FB951C3DE647F208A")
_MDS = ((0x01, 0xEF, 0x5B, 0x5B), (0x5B, 0xEF, 0xEF, 0x01), (0xEF, 0x5B, 0x01, 0xEF), (0xEF, 0x01, 0xEF, 0x5B))
_RS = ((0x01, 0xA4, 0x55, 0x87, 0x5A, 0x58, 0xDB, 0x9E), (0xA4, 0x56, 0x82, 0xF3, 0x1E, 0xC6, 0x68, 0xE5),
       (0x02, 0xA1, 0xFC, 0xC1, 0x47, 0xAE, 0x3D, 0x19), (0xA4, 0x55, 0x87, 0x5A, 0x58, 0xDB, 0x9E, 0x03))
M32 = 0xFFFFFFFF


def _permutation(digits):
    t = [int(c, 16) for c in digits]
    out = []
    for x in range(256):
        a, b = x >> 4, x & 15
        for k in (0, 32):
            a, b = a ^ b, a ^ ((b >> 1) | (b << 3) & 15) ^ (a << 3) & 15
            a, b = t[k + a], t[k + 16 + b]
        out.append(b << 4 | a)
    return out


_Q0, _Q1 = map(_permutation, _T)


def _mul(a, b, poly):
    out = 0
    while b:
        if b & 1:
            out ^= a
        a <<= 1
        if a & 0x100:
            a ^= poly
        b >>= 1
    return out


_COLUMNS = [[sum(_mul(y, _MDS[r][c], 0x169) << 8 * r for r in range(4)) for y in range(256)] for c in range(4)]
_ORDER = ((_Q1, _Q0, _Q0, _Q1, _Q1), (_Q0, _Q0, _Q1, _Q1, _Q0), (_Q1, _Q1, _Q0, _Q0, _Q0), (_Q0, _Q1, _Q1, _Q0, _Q1))


def _h_tables(words):
    """h 函數對四個位元組各做一張 256 格的表，查表後 XOR 起來就是結果。words：2～4 組 4 位元組的金鑰。"""
    tables = []
    for c, order in enumerate(_ORDER):
        row = list(range(256))
        for i in range(len(words) - 1, -1, -1):
            row = [order[i + 1][y] ^ words[i][c] for y in row]
        tables.append([_COLUMNS[c][order[0][y]] for y in row])
    return tables


def _rol(x, n):
    return (x << n | x >> 32 - n) & M32


def decrypt_cbc(key, iv, data):
    """data 長度是 16 的倍數；金鑰不是 16、24、32 位元組時補 0。"""
    key = key.ljust(max(16, -(-len(key) // 8) * 8), b"\0")
    halves = [key[i:i + 8] for i in range(0, len(key), 8)]
    even, odd = _h_tables([h[:4] for h in halves]), _h_tables([h[4:] for h in halves])
    sub = []
    for i in range(20):
        a = b = 0
        for c in range(4):
            a ^= even[c][2 * i]
            b ^= odd[c][2 * i + 1]
        b = _rol(b, 8)
        sub += [(a + b) & M32, _rol((a + 2 * b) & M32, 9)]
    t0, t1, t2, t3 = _h_tables([bytes(_xor_all(_mul(m, r, 0x14D) for m, r in zip(h, row)) for row in _RS)
                                for h in reversed(halves)])
    rounds = [(sub[8 + 2 * r], sub[9 + 2 * r]) for r in range(15, -1, -1)]
    k0, k1, k2, k3, k4, k5, k6, k7 = sub[:8]
    p0, p1, p2, p3 = struct.unpack("<4I", iv)
    out = []
    for c0, c1, c2, c3 in struct.iter_unpack("<4I", data):
        a, b, c, d = c0 ^ k4, c1 ^ k5, c2 ^ k6, c3 ^ k7
        for ka, kb in rounds:
            x = t0[a & 255] ^ t1[a >> 8 & 255] ^ t2[a >> 16 & 255] ^ t3[a >> 24]
            y = t1[b & 255] ^ t2[b >> 8 & 255] ^ t3[b >> 16 & 255] ^ t0[b >> 24]
            c = ((c << 1 | c >> 31) & M32) ^ (x + y + ka & M32)
            d ^= x + 2 * y + kb & M32
            a, b, c, d = c, d >> 1 | (d & 1) << 31, a, b
        out.append(struct.pack("<4I", c ^ k0 ^ p0, d ^ k1 ^ p1, a ^ k2 ^ p2, b ^ k3 ^ p3))
        p0, p1, p2, p3 = c0, c1, c2, c3
    return b"".join(out)


def _xor_all(values):
    out = 0
    for v in values:
        out ^= v
    return out
